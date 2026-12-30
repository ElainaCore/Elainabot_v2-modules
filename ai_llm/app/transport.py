"""对中央模块的模型请求统一排队、选密钥和预留用量。"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import aiohttp

from .accounting import Ledger, has_limit
from .policy import AdmissionError, Gate, classify, keys, same_connection
from .providers import provider_spec
from .tokens import _local_count


def _cooldown(response, default):
    retry = response.headers.get('Retry-After')
    if retry:
        try:
            wait = float(retry)
        except ValueError:
            try:
                wait = (parsedate_to_datetime(retry) - datetime.now(UTC)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                wait = default
        if math.isfinite(wait):
            return max(1, min(86400, wait))
    return default


def _cap_output(data: bytes, cap: int) -> bytes:
    wire = json.loads(data)
    for field in ('max_tokens', 'max_completion_tokens', 'max_output_tokens'):
        if field in wire:
            wire[field] = cap
            break
    else:
        wire['generationConfig']['maxOutputTokens'] = cap
    return json.dumps(wire, ensure_ascii=False, separators=(',', ':')).encode()


def _native_input(payload, model):
    # 只对可见输入估算预留。内联附件的开销须以上游实际计量为准。
    def fragments(value):
        if isinstance(value, str):
            if not value.startswith('data:'):
                yield value
        elif isinstance(value, dict):
            for key, item in value.items():
                if key not in ('model', 'file_data', 'inlineData', 'audio_url', 'tools'):
                    yield from fragments(item)
        elif isinstance(value, list):
            for item in value:
                yield from fragments(item)

    text = '\n'.join(fragments(payload))
    return _local_count({'model': model, 'messages': [{'role': 'user', 'content': text}]}, '')[0]


class TransportMixin:
    if TYPE_CHECKING:
        _config: dict
        _provider: Any
        _chat_http: Any
        audit: Any

    def _init_transport(self, directory: str) -> None:
        self._native_dir = directory
        self._ledger = Ledger(directory)
        self._gates: dict[str, Gate] = {}
        self._request_owners: dict[str, str] = {}
        self._active_key: ContextVar[str] = ContextVar('llm_key', default='main')

    @staticmethod
    def classify_error(error):
        return classify(error)

    def usage_report(self, start='', end='') -> dict:
        return {'items': self._ledger.report(start, end), 'currency': '按配置单价'}

    def _busy_providers(self):
        busy = set()
        for provider in self._config['providers']:
            gate = self._gates.get(provider['id'])
            if not gate:
                continue
            gate.prune()
            rate = provider['requests_per_minute']
            if (gate.active >= provider['max_concurrency'] or (rate and len(gate.starts) >= rate)
                    or not any(k['enabled'] and k['id'] not in gate.cooldowns for k in keys(provider))):
                busy.add(provider['id'])
        return busy

    def _keys_unavailable(self, provider: dict) -> bool:
        gate = self._gates.get(provider['id'])
        if gate:
            gate.prune()
        return not any(
            k['enabled'] and (not gate or k['id'] not in gate.cooldowns) for k in keys(provider)
        )

    def limits(self, provider_id: str) -> dict:
        provider = next((p for p in self._config['providers'] if p['id'] == provider_id), None)
        if not provider:
            raise ValueError('接口不存在')
        gate = self._gates.setdefault(provider_id, Gate())
        gate.prune()
        today = date.today().isoformat()
        rows = self._ledger.report(today, today)
        pending = self._ledger.reserved()
        items = []
        for key in keys(provider):
            until, reason = gate.cooldowns.get(key['id'], (0, ''))
            items.append({
                **{k: key[k] for k in ('id', 'name', 'enabled', 'daily_limit')},
                'used_tokens': sum(r['total_tokens'] for r in rows
                                   if r['provider_id'] == provider_id and r['key_id'] == key['id']),
                'reserved_tokens': sum(r['total_tokens'] for r in pending
                                       if r['provider_id'] == provider_id and r['key_id'] == key['id']),
                'cooldown_seconds': max(0, math.ceil(until - time.monotonic())), 'last_error': reason,
            })
        return {'active': gate.active, 'waiting': len(gate.waiters),
                'requests_last_minute': len(gate.starts), 'keys': items}

    @staticmethod
    def _response_key(response) -> str:
        key_id: str = response._llm_key_id
        return key_id

    async def _native_usage(self, provider, model, operation, consumer_plugin, usage, *, key_id='', receipt=''):
        try:
            self._ledger.record(provider, key_id or self._active_key.get(), consumer_plugin or 'unknown',
                                model, operation, usage, receipt)
        except (OSError, sqlite3.Error):
            # 此时上游已完成请求，不能将账本写入失败当成模型错误重放。
            logging.getLogger(__name__).exception('模型用量写入失败')
            if receipt:
                raise

    def _select_key(self, gate, provider, user, model, tried, fixed, inputs, outputs, metered, fixed_output):
        pool = list(keys(provider))
        error = None
        for i in range(len(pool)):
            index = (gate.cursor + i) % len(pool)
            key = pool[index]
            if not key['enabled'] or key['id'] in tried or (fixed and key['id'] != fixed):
                continue
            if key['id'] in gate.cooldowns:
                continue
            try:
                hold, allowed = self._ledger.reserve(
                    provider, key, user, model, self._config['budgets'], inputs, outputs,
                    fixed_output=fixed_output,
                ) if metered else ('', outputs)
            except AdmissionError as exc:
                if exc.code != 'key_limit':
                    raise
                error = exc
                continue
            if not fixed:
                gate.cursor = (index + 1) % len(pool)
            return key, hold, allowed
        raise error or AdmissionError('key_cooldown', '没有可用密钥，请检查启用状态和冷却时间')

    @asynccontextmanager
    async def _managed_post(
        self, provider, endpoint, *, model, operation, consumer_plugin='', headers=None,
        data=None, json=None, timeout=None, method='POST', key_id='', data_factory=None,
        input_tokens=0, output_tokens=0, run_id='', **kwargs,
    ) -> AsyncGenerator[aiohttp.ClientResponse, None]:
        base, url = urlsplit(provider['base_url']), urlsplit(endpoint)
        if (base.scheme, base.netloc) != (url.scheme, url.netloc):
            raise ValueError('上游请求地址必须属于所选接口')
        gate = self._gates.setdefault(provider['id'], Gate())
        user = consumer_plugin or self._request_owners.get(run_id) or 'unknown'
        tried: set[str] = set()
        kwargs['allow_redirects'] = False
        metered = operation not in ('models', 'count_tokens') and not (
            operation == 'batch' and (method == 'GET' or endpoint.endswith('/cancel'))
        )
        if metered and json and operation != 'batch' and has_limit(self._config, provider, model, user):
            input_tokens = await asyncio.to_thread(_native_input, json, model)
            if operation in ('search', 'file'):
                output_tokens = self._config['max_tokens']
        while True:
            await gate.acquire(provider)
            hold = ''
            try:
                key, hold, allowed = self._select_key(
                    gate, provider, user, model, tried, key_id, input_tokens, output_tokens, metered,
                    operation == 'batch',
                )
                tried.add(key['id'])
                actual = data_factory() if data_factory else data
                if json and operation in ('search', 'file') and output_tokens:
                    if provider['api_type'] == 'gemini':
                        json.setdefault('generationConfig', {})['maxOutputTokens'] = allowed
                    else:
                        json['max_output_tokens'] = allowed
                elif output_tokens and allowed < output_tokens:
                    actual = _cap_output(actual, allowed)
                outgoing = {k: v for k, v in (headers or {}).items() if k.lower() not in ('authorization', 'x-goog-api-key')}
                protocol = provider_spec(provider.get('api_type', '')).protocol
                outgoing.update(protocol.authorize(key['api_key']))
                session = self._chat_http()
                send = getattr(session, method.lower())
                if json is not None:
                    kwargs['json'] = json
                if actual is not None:
                    kwargs['data'] = actual
                gate.starts.append(time.monotonic())
                async with send(endpoint, headers=outgoing, timeout=timeout, **kwargs) as response:
                    response._llm_key_id = key['id']
                    response._llm_hold = hold
                    if response.status in (400, 401, 402, 403, 429):
                        detail = (await response.text(errors='replace'))[:1500]
                        reason = classify(f'HTTP {response.status}: {detail}')
                        # 单 Key 的 429 可能只针对当前模型。若上游没有给出等待时间，
                        # 由模型冷却处理，保留同接口切换模型的机会。
                        pool_limit = provider.get('key_pool') or response.headers.get('Retry-After')
                        blocked = reason in ('authentication', 'insufficient_balance') and key['api_key']
                        if blocked or (reason == 'rate_limit' and pool_limit):
                            delay = _cooldown(response, provider['key_cooldown'])
                            current = self._provider(provider['id'])
                            if current and same_connection(provider, current):
                                gate.cooldowns[key['id']] = (time.monotonic() + delay, reason)
                            # 只在明确拒绝请求时换密钥，绝不重试已经开始输出的响应。
                            if not key_id and (not isinstance(actual, aiohttp.FormData) or data_factory) and any(
                                k['enabled'] and k['id'] not in tried and k['id'] not in gate.cooldowns
                                for k in keys(provider)
                            ):
                                if run_id:
                                    self.audit.event(run_id, 'key_switch', {'provider_id': provider['id'],
                                                                           'model': model, 'error': reason})
                                continue
                    if operation not in ('chat', 'stream'):
                        self._active_key.set(key['id'])
                    yield response
                    return
            finally:
                self._ledger.pending.pop(hold, None)
                gate.release()
