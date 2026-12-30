"""管理模型目录、路由候选、健康状态和能力探测。"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import aclosing
from typing import TYPE_CHECKING, Any

import aiohttp

from . import policy, routing
from .chat.output import _ResponseFormat, _strip_hidden_reasoning
from .inference import apply_inference
from .policy import AIProviderError, AIServiceError
from .providers import _provider_endpoint, _provider_headers, provider_spec
from .providers.chat import _adapt_chat_payload, _message_text
from .stream_tools import ToolCallStream


class ModelMixin:
    if TYPE_CHECKING:
        _config: dict
        _lock: asyncio.Lock
        _probe_slots: asyncio.Semaphore
        _health: dict
        _plain_only: set
        _cooldowns: dict
        _busy_providers: Any
        _save_callback: Any
        _managed_post: Any
        _request: Any
        _request_once: Any
        _stream_candidate: Any

    def _provider(self, provider_id: str = '') -> dict | None:
        target = provider_id or self._config['active_provider']
        return next((item for item in self._config['providers'] if item['id'] == target and item['enabled']), None)

    def available(self) -> bool:
        """检查服务是否至少有一个可用模型。"""
        # 关闭自动切换时，调用方仍然可以显式选择其他接口或模型。
        return bool(self._config.get('enabled')) and any(
            p['enabled'] and set(p['models']).difference(p['disabled_models'])
            for p in self._config['providers']
        )

    def _candidates(self, provider_id: str = '', model: str = '') -> list[tuple[dict, str]]:
        primary = self._provider(provider_id)
        if primary is None:
            return []
        providers = [primary]
        # 用户指定模型、接口留空时应在整个启用目录里定位该模型。
        # 选中以后仍只使用一个候选，不改变自动切换开关。
        if (self._config['auto_switch'] or model) and not provider_id:
            providers.extend(sorted(
                [item for item in self._config['providers'] if item['enabled'] and item['id'] != primary['id']],
                key=lambda item: (-item['priority'], item['id']),
            ))
        result: list[tuple[dict, str]] = []
        for provider in providers:
            if model:
                disabled = set(provider.get('disabled_models', []))
                catalog = {
                    *(provider.get('models') or []),
                    *(provider.get('model_priority') or []),
                    provider.get('model'),
                }
                models = [model] if model in catalog and model not in disabled else []
            elif provider['model_priority_enabled'] and self._config['auto_switch']:
                models = [
                    item for item in provider['model_priority']
                    if item not in provider.get('disabled_models', [])
                ]
            else:
                models = (
                    [provider['model']]
                    if provider['model'] not in provider.get('disabled_models', [])
                    else []
                )
            result.extend((provider, candidate) for candidate in models if candidate)
        return result

    def _chat_candidates(
        self, provider_id: str, model: str, remaining: float | None, *,
        messages: list[dict] | None = None, task_type: str = '', stream: bool = False,
        tools: bool = False, structured: bool = False, reasoning_effort: str = '',
        include_backups: bool = False,
    ) -> list[tuple[dict, str]]:
        if task_type and task_type not in routing.TASKS:
            raise ValueError('未知任务类型')
        candidates = self._candidates(provider_id, model)
        if model:
            return candidates[:1]
        vision = routing.has_image(messages or []) or task_type == 'vision'
        automatic = self._config['smart_routing']
        route = self._config['task_routes'].get('vision' if vision else task_type or 'chat', {}) if automatic else {}
        if route and (not provider_id or provider_id == route['provider_id']):
            # 任务首选属于显式配置。关闭自动切换时也可指定，但只使用一个候选。
            preferred = self._candidates(route['provider_id'], route.get('model', '')) if self._provider(route['provider_id']) else []
            if preferred:
                keys = {(p['id'], m) for p, m in preferred}
                candidates = [*preferred, *((p, m) for p, m in candidates if (p['id'], m) not in keys)]
        else:
            route = {}
        if not self._config['auto_switch']:
            return candidates[:1]
        now = time.monotonic()
        self._cooldowns = {k: v for k, v in self._cooldowns.items() if v > now}
        if automatic:
            candidates = routing.rank(
                candidates, route, self._cooldowns, vision=vision, stream=stream, tools=tools, structured=structured,
                reasoning=(reasoning_effort or self._config['reasoning_effort']) not in ('', 'none', 'auto'),
                busy=self._busy_providers(),
            )
        elif remaining is not None:
            candidates.sort(key=lambda pair: self._cooldowns.get((pair[0]['id'], pair[1]), 0))
        return candidates[:2] if remaining is not None and not include_backups else candidates

    def _current_provider(self, provider: dict) -> dict | None:
        # 请求可能跨越一次配置保存。旧接口的检测结果不能落到同名的新接口上。
        current = self._provider(provider['id'])
        if current and policy.same_connection(provider, current):
            return current
        return None

    def _model_health(self, provider: dict, model: str, error: Exception | None = None):
        if not self._current_provider(provider):
            return
        key = (provider['id'], model)
        category = policy.classify(error) if error else ''
        if category in ('budget', 'key_limit', 'queue_timeout'):
            return
        detail = (str(error) or type(error).__name__) if error else ''
        self._health[key] = {'ok': error is None, 'error': detail[:160], 'category': category, 'checked_at': int(time.time())}
        if error is None:
            self._cooldowns.pop(key, None)
        elif category in ('connection', 'timeout', 'rate_limit', 'upstream', 'authentication', 'insufficient_balance', 'key_cooldown'):
            self._cooldowns[key] = time.monotonic() + 60

    def _observe(self, provider: dict, model: str, **flags):
        # 仅当能力结论改变时持久化，不为每个 token 或每条消息重复写配置。
        current = self._current_provider(provider)
        if current and model in current['models'] and routing.observe(current, model, **flags):
            try:
                self._save_callback(self._config)
            except Exception:
                logging.getLogger(__name__).warning('模型能力仅保存在内存中，写入配置失败')

    async def fetch_models(self, provider_id: str) -> list[str]:
        provider = self._provider(provider_id)
        if provider is None:
            raise AIServiceError('接口不存在或未启用')
        headers = _provider_headers(provider)
        timeout = aiohttp.ClientTimeout(total=min(60, self._config['request_timeout']))
        async with self._managed_post(
            provider, _provider_endpoint(provider, 'models_path'), headers=headers,
            timeout=timeout, method='GET', operation='models', model='', consumer_plugin='admin',
        ) as response:
            raw = await response.text()
            if response.status < 200 or response.status >= 300:
                raise AIServiceError(f'HTTP {response.status}: {raw[:200]}')
        try:
            payload = json.loads(raw)
            rows, models = provider_spec(provider['api_type']).protocol.models(payload)
        except (AttributeError, TypeError, json.JSONDecodeError) as error:
            raise AIServiceError('接口未返回有效的模型列表') from error
        if not models:
            raise AIServiceError('接口未返回模型')
        async with self._lock:
            current = self._current_provider(provider)
            if not current or current['models_path'] != provider['models_path'] or current['models'] != provider['models']:
                raise AIServiceError('获取模型期间接口或目录已更改，请重新获取')
            # 先构建新目录并持久化。保存失败时，正在使用的模型和排序保持原状。
            target = current.copy()
            target['models'] = models
            windows = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                name = str(row.get('id') or row.get('name') or '').removeprefix('models/')
                limit = str(row.get('context_length') or row.get('context_window') or row.get('inputTokenLimit') or '')
                if name in models and limit.isdigit() and len(limit) <= 10 and int(limit):
                    windows[name] = int(limit)
            target['model_windows'] = windows
            target['model_priority'] = [m for m in target['model_priority'] if m in models]
            target['model_priority'].extend(m for m in models if m not in target['model_priority'])
            target['disabled_models'] = [m for m in target.get('disabled_models', []) if m in models]
            target['capabilities'] = routing.capabilities(target.get('capabilities', {}), models)
            target['health'] = {
                model: health for model, health in (target.get('health') or {}).items()
                if model in models
            }
            if target['model'] not in models:
                target['model'] = models[0]
            providers = [target if item is current else item for item in self._config['providers']]
            updated = {**self._config, 'providers': providers}
            self._save_callback(updated)
            self._config = updated
        return models

    async def probe_models(
        self, provider_id: str, models: list[str] | None = None, *, apply_results: bool = False,
    ) -> list[dict]:
        provider = self._provider(provider_id)
        if provider is None:
            raise AIServiceError('接口不存在或未启用')
        disabled = set(provider.get('disabled_models', []))
        requested = provider.get('models', []) if models is None else models
        candidates = list(dict.fromkeys(
            str(model).strip() for model in requested
            if str(model).strip() and (apply_results or str(model).strip() not in disabled)
        ))[:100]
        if not candidates:
            raise AIServiceError('该接口没有可测活模型')
        semaphore = asyncio.Semaphore(4)

        async def probe(model: str) -> dict:
            started = time.perf_counter()
            try:
                async with semaphore:
                    result = await self._request(provider, {
                        'model': model, 'messages': [{'role': 'user', 'content': '只回复 OK。'}],
                        'max_tokens': 64,
                    })
                    choices = result.get('choices') or []
                    if not choices or not isinstance(choices[0].get('message'), dict):
                        raise AIProviderError('测活响应缺少 message')
                    message = choices[0]['message']
                    reply = _strip_hidden_reasoning(_message_text(message.get('content')))
                    limited = choices[0].get('finish_reason') == 'length'
                    if not (reply or message.get('tool_calls') or limited):
                        raise AIProviderError('接口成功响应但无有效输出，请检查模型类型与内容限制')
                result = {
                    'model': model, 'ok': True,
                    'latency_ms': round((time.perf_counter() - started) * 1000),
                    'reply': reply[:100], 'error': '',
                    'warning': '输出预算已耗尽，接口连通但尚未生成正文' if limited and not reply else '',
                    'usage': result.get('usage') or {},
                }
            except (AIServiceError, aiohttp.ClientError, TimeoutError) as error:
                result = {
                    'model': model, 'ok': False,
                    'latency_ms': round((time.perf_counter() - started) * 1000),
                    'reply': '', 'error': (str(error) or type(error).__name__)[:160],
                }
            # 同批次其他模型可能很慢，按本模型实际完成时间更新状态。
            result['checked_at'] = int(time.time())
            if self._current_provider(provider):
                key = (provider['id'], model)
                self._health[key] = {k: v for k, v in result.items() if k not in ('model', 'usage')}
                if result['ok']:
                    self._cooldowns.pop(key, None)
                else:
                    self._cooldowns[key] = time.monotonic() + 60
            return result

        results = await asyncio.gather(*(probe(model) for model in candidates))
        async with self._lock:
            target = self._current_provider(provider)
            if target:
                if apply_results:
                    successful = [item['model'] for item in results if item['ok']]
                    old_priority = list(target.get('model_priority') or target.get('models') or [])
                    target['model_priority'] = successful + [
                        model for model in old_priority
                        if model not in successful and model in target.get('models', [])
                    ]
                    target['disabled_models'] = [
                        model for model in target.get('disabled_models', []) if model not in successful
                    ]
                health = target.setdefault('health', {})
                for result in results:
                    record = {
                        'ok': bool(result['ok']),
                        'error': str(result.get('error') or '')[:160],
                        'checked_at': result['checked_at'],
                        'latency_ms': int(result.get('latency_ms') or 0),
                        'reply': str(result.get('reply') or '')[:200],
                        'warning': str(result.get('warning') or '')[:200],
                    }
                    health[result['model']] = record
                self._save_callback(self._config)
        return results

    async def _probe_feature(self, provider: dict, model: str, feature: str) -> bool | None:
        payload = routing.probe_payload(model, feature)
        if feature in ('stream', 'tool_stream'):
            calls = ToolCallStream()
            async with aclosing(self._stream_candidate(
                provider, model, payload['messages'], '', None, None,
                inference={}, source_payload=payload, calls=calls,
            )) as source:
                async for event in source:
                    if event['type'] == 'done':
                        if feature == 'stream':
                            return calls.sse
                        return calls.sse and routing.probe_called(event.get('_tool_message') or {})
            return None
        if feature == 'structured':
            payload['response_format'] = _ResponseFormat(routing.PROBE_SCHEMA, '', False).parameter()
        if feature == 'reasoning':
            apply_inference(payload, provider, self._config, {'reasoning_effort': 'low', 'service_tier': 'default'})
            if not any(k in payload for k in ('reasoning', 'reasoning_effort', 'thinkingConfig', 'thinking', 'enable_thinking')):
                if provider['api_type'] == 'gemini':
                    payload['thinkingConfig'] = {'thinkingBudget': 128}
                else:
                    payload['reasoning_effort'] = 'low'
            # 不移除探测参数重试，接口忽略它也不能据此判为支持。
            data = await self._request_once(provider, _adapt_chat_payload(provider, payload))
            return True if data.get('_reasoning_observed') else None
        data = await self._request(provider, payload)
        choice = (data.get('choices') or [{}])[0]
        if choice.get('finish_reason') in ('length', 'content_filter'):
            return None
        message = choice.get('message') or {}
        if message.get('refusal') or not (message.get('content') or message.get('tool_calls')):
            return None
        if feature == 'tools':
            return routing.probe_called(message)
        text = _strip_hidden_reasoning(_message_text(message.get('content'))).strip()
        if not text:
            return None
        if feature == 'vision':
            return text.lower().strip(' .。!！') in ('red', '红', '红色', '紅', '紅色')
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return False
        return isinstance(obj, dict) and set(obj) == {'ok'} and obj['ok'] is True

    async def probe_capabilities(self, provider_id: str, models: list[str]) -> list[dict]:
        """主动探测仅在面板显式触发。超时、限流等不覆盖已知结论。"""
        provider = self._provider(provider_id) if provider_id else None
        if not self._config['enabled'] or not provider:
            raise ValueError('请先启用中央 AI 服务和指定接口')
        if not isinstance(models, list) or not 1 <= len(models) <= 20:
            raise ValueError('每批请选择 1 至 20 个模型')
        if any(not isinstance(m, str) or m not in provider['models'] for m in models):
            raise ValueError('请先保存需要检测的模型')

        async def probe(model: str) -> tuple[str, dict]:
            flags: dict = {}
            async with self._probe_slots:
                for feature in routing.FEATURES:
                    if feature == 'tool_stream' and (flags.get('stream') is False or flags.get('tools') is False):
                        flags[feature] = False
                        continue
                    try:
                        async with asyncio.timeout(min(self._config['request_timeout'], 15)):
                            flags[feature] = await self._probe_feature(provider, model, feature)
                    except AIProviderError as error:
                        detail = str(error)
                        if isinstance(error, policy.AdmissionError) or detail.startswith(('HTTP 401:', 'HTTP 403:', 'HTTP 404:', 'HTTP 429:', 'HTTP 5')):
                            break
                        keys = ('stream', 'tools') if feature == 'tool_stream' else (feature,)
                        if any(routing.unsupported(detail, key) for key in keys):
                            flags[feature] = False
                    except (aiohttp.ClientError, TimeoutError):
                        break
            return model, flags

        results = await asyncio.gather(*(probe(model) for model in dict.fromkeys(models)))
        async with self._lock:
            current = self._current_provider(provider)
            if not current:
                raise ValueError('检测期间接口发生变化，请重新检测')
            records = []
            for model, flags in results:
                if model not in current['models']:
                    continue
                saved = current['capabilities'].setdefault(model, {})
                if any(isinstance(v, bool) for v in flags.values()):
                    routing.observe(current, model, **flags)
                    saved['checked_at'] = int(time.time())
                if flags.get('structured') is True:
                    for tools in (True, False):
                        self._plain_only.discard((provider_id, model, tools))
                records.append({
                    'model': model, **{k: saved.get(k) for k in routing.FEATURES},
                    'checked_at': saved.get('checked_at', 0),
                })
            self._save_callback(self._config)
            return records
