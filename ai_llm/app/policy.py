"""接口运行配置、错误分类和单接口的公平排队。"""
from __future__ import annotations

import asyncio
import math
import re
import time
import uuid
from collections import deque
from urllib.parse import urlsplit

import aiohttp

from .native_features.catalog import NATIVE_FIELDS
from .tool_context import context_overflow


class AIServiceError(RuntimeError):
    pass


class AIProviderError(AIServiceError):
    """可在工具执行和输出开始前尝试下一候选。"""

    @property
    def category(self):
        return classify(self)


class AdmissionError(AIProviderError):
    def __init__(self, category: str, detail: str):
        self.code = category
        super().__init__(detail)


def classify(error: Exception | str) -> str:
    if isinstance(error, AdmissionError):
        return error.code
    text = str(error).lower()
    if isinstance(error, TimeoutError) or text.startswith(('http 408:', 'http 504:')) or '超时' in text:
        return 'timeout'
    if isinstance(error, aiohttp.ClientError):
        return 'connection'
    if text.startswith('http 402:') or any(k in text for k in (
        'insufficient_quota', 'insufficient_balance', 'insufficient balance', 'not enough credits',
        'exceeded your current quota', 'credit balance', 'billing_hard_limit', '余额不足', '额度不足',
    )):
        return 'insufficient_balance'
    if text.startswith('http 429:') or 'rate_limit' in text or 'rate limit' in text:
        return 'rate_limit'
    if text.startswith(('http 401:', 'http 403:')):
        return 'authentication'
    if context_overflow(Exception(str(error))):
        return 'context_length'
    if text.startswith(('http 400:', 'http 422:')):
        if any(k in text for k in ('unsupported', 'not support', 'unknown', 'unrecognized', 'not allowed',
                                    'extra_forbidden', 'not permitted', '不支持', '未知参数')):
            return 'unsupported_parameter'
        return 'invalid_request'
    if text.startswith('http 5'):
        return 'upstream'
    if text.startswith('http 404:'):
        return 'not_found'
    return 'invalid_response'


NUMBERS = {
    'max_concurrency': (4, 1, 128), 'requests_per_minute': (0, 0, 1000000),
    'queue_timeout': (30, 0, 3600), 'key_cooldown': (60, 1, 86400),
    'main_key_daily_limit': (0, 0, 10**15),
}


def _price(value):
    if value in ('', None):
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError('单价和预算必须是非负数')
    return value


def normalize_operations(config):
    native = config.get('native') or {}
    config['native'] = {}
    for feature in NATIVE_FIELDS:
        raw = native.get(feature) or {}
        item = {k: str(raw.get(k) or '').strip() for k in ('provider_id', 'model', 'path')}
        if feature == 'tts':
            item['voice'] = str(raw.get('voice') or '').strip()
        path = item['path']
        if path and (not path.startswith('/') or path.startswith('//') or urlsplit(path).netloc
                     or any(c in path for c in ('?', '#', '\\', '\r', '\n')) or '..' in path.split('/')):
            raise ValueError('扩展接口路径须以单个 / 开头，不含域名、查询参数和相对跳转')
        config['native'][feature] = item
    rules = []
    for rule in config.get('budgets') or []:
        if not isinstance(rule, dict):
            raise ValueError('预算规则必须为对象')
        rules.append({
            **{k: str(rule.get(k) or '').strip() for k in ('plugin', 'task', 'model', 'provider_id')},
            'daily_tokens': max(0, int(rule.get('daily_tokens') or 0)),
            'daily_cost': _price(rule.get('daily_cost')) or 0,
        })
    config['budgets'] = rules


def normalize_provider(item):
    for field, (default, low, high) in NUMBERS.items():
        value = item.get(field)
        item[field] = max(low, min(high, int(default if value in ('', None) else value)))
    if item.get('prompt_cache') not in ('auto', 'key', '24h', 'off'):
        item['prompt_cache'] = 'auto'
    pool = []
    ids, secrets = {'main'}, {item['api_key']}
    for raw in item.get('key_pool') or []:
        key = str(raw.get('api_key') or '').strip()
        if not key:
            continue
        if key == '********' or key in secrets:
            raise ValueError('请检查接口是否重复添加密钥，或重新填写新增密钥')
        key_id = str(raw.get('id') or uuid.uuid4().hex)
        if key_id in ids or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', key_id):
            raise ValueError('密钥 ID 无效或重复')
        ids.add(key_id)
        secrets.add(key)
        pool.append({
            'id': key_id, 'api_key': key, 'name': str(raw.get('name') or f'密钥 {len(pool) + 1}')[:80],
            'enabled': bool(raw.get('enabled', True)), 'daily_limit': max(0, int(raw.get('daily_limit') or 0)),
        })
    item['key_pool'] = pool
    settings = {}
    for model, raw in (item.get('model_settings') or {}).items():
        if not model or not isinstance(raw, dict):
            continue
        tokenizer = str(raw.get('tokenizer') or '')
        if tokenizer not in ('', 'auto', 'o200k_base', 'cl100k_base', 'remote'):
            raise ValueError('不支持的分词器')
        settings[str(model)] = {
            'context_window': max(0, int(raw.get('context_window') or 0)), 'tokenizer': tokenizer,
            **{key: _price(raw.get(key)) for key in ('input_price', 'output_price', 'cached_price')},
        }
    item['model_settings'] = settings


def restore_keys(provider, previous):
    if 'key_pool' not in provider:
        provider['key_pool'] = previous.get('key_pool', [])
    old = {k['id']: k for k in previous.get('key_pool', [])}
    for item in provider.get('key_pool') or []:
        if item.get('api_key') in ('', '********') and item.get('api_key_set'):
            prior = old.get(item.get('id'))
            if not prior:
                raise ValueError('密钥已变更，请刷新后重试')
            item['api_key'] = prior['api_key']
        item.pop('api_key_set', None)


def same_connection(before: dict, after: dict) -> bool:
    """只比较决定请求去向和使用哪个账户的字段，不比较备注、限额等管理设置。"""
    def pool(item):
        return [(k.get('id'), k.get('api_key'), k.get('enabled', True)) for k in item.get('key_pool', [])]

    return all(before.get(k) == after.get(k) for k in ('base_url', 'api_type', 'chat_path', 'api_key')) and (
        pool(before) == pool(after)
    )


def keys(provider):
    pool = provider.get('key_pool') or []
    if provider.get('api_key') or not pool:
        yield {'id': 'main', 'name': '主密钥', 'api_key': provider.get('api_key', ''),
               'enabled': True, 'daily_limit': provider.get('main_key_daily_limit', 0)}
    yield from pool


class Gate:
    """每个实例服务一个接口，按到达顺序排队。窗口按实际 HTTP 请求计数。"""

    def __init__(self):
        self.active = 0
        self.waiters = deque()
        self.starts = deque()
        self.changed = asyncio.Event()
        self.cooldowns = {}
        self.cursor = 0

    def prune(self):
        now = time.monotonic()
        while self.starts and self.starts[0] <= now - 60:
            self.starts.popleft()
        self.cooldowns = {k: v for k, v in self.cooldowns.items() if v[0] > now}

    async def acquire(self, provider):
        ticket = object()
        self.waiters.append(ticket)
        until = time.monotonic() + provider.get('queue_timeout', 30)
        rate = provider.get('requests_per_minute', 0)
        try:
            while True:
                self.prune()
                now = time.monotonic()
                available = self.active < provider.get('max_concurrency', 4)
                limited = rate and len(self.starts) >= rate
                if self.waiters[0] is ticket and available and not limited:
                    self.active += 1
                    return
                if now >= until:
                    raise AdmissionError('queue_timeout', '接口排队超时，请稍后重试')
                delay = until - now
                if limited:
                    delay = min(delay, max(.001, self.starts[0] + 60 - now))
                self.changed.clear()
                try:
                    async with asyncio.timeout(delay):
                        await self.changed.wait()
                except TimeoutError:
                    pass
        finally:
            self.waiters.remove(ticket)
            self.changed.set()

    def release(self):
        self.active -= 1
        self.changed.set()
