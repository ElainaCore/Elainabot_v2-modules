"""模型窗口、分词和原生提示词缓存策略。"""
from __future__ import annotations

import asyncio
import hashlib
import json
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import aiohttp

from .accounting import has_limit
from .policy import AIProviderError
from .providers import count_request

# 仅使用公开模型 ID 的窗口值，接口目录和管理员覆盖始终优先。
_WINDOWS = {
    'gpt-4o': 128000, 'gpt-4o-mini': 128000, 'o3': 200000, 'o4-mini': 200000,
    'gpt-4.1': 1047576, 'gpt-4.1-mini': 1047576, 'gpt-4.1-nano': 1047576,
    'gpt-5': 400000, 'gpt-5-mini': 400000, 'gpt-5-nano': 400000,
    'gpt-5.1': 400000, 'gpt-5.2': 400000,
}


def cache_options(provider, payload, consumer):
    mode = provider.get('prompt_cache', 'auto')
    if mode not in ('key', '24h') or provider.get('api_type') == 'gemini':
        return
    # 保持插件、接口和模型间隔离。动态用户输入不参与缓存键，也不落盘。
    seed = json.dumps([provider['id'], payload['model'], consumer], ensure_ascii=False)
    payload['prompt_cache_key'] = hashlib.sha256(seed.encode()).hexdigest()[:40]
    if mode == '24h':
        payload['prompt_cache_retention'] = '24h'


def window_for(provider, model):
    setting = provider.get('model_settings', {}).get(model, {})
    return int(setting.get('context_window') or provider.get('model_windows', {}).get(model)
               or _WINDOWS.get(model.lower(), 0))


@lru_cache(maxsize=3)
def _encoding(name):
    try:
        import tiktoken
        return tiktoken.get_encoding(name)
    except (ImportError, OSError, ValueError, RuntimeError):
        return None


def _local_count(payload, tokenizer):
    name = payload['model'].lower().split('/')[-1]
    if tokenizer in ('', 'auto'):
        if name.startswith(('gpt-4o', 'gpt-4.', 'gpt-5', 'o1', 'o3', 'o4')):
            tokenizer = 'o200k_base'
        elif name.startswith(('gpt-3.5', 'gpt-4')):
            tokenizer = 'cl100k_base'
        else:
            tokenizer = ''
    enc = _encoding(tokenizer) if tokenizer else None

    def size(value):
        if isinstance(value, dict):
            if value.get('type') in ('image_url', 'input_image', 'input_audio', 'input_file'):
                return 1024
            return sum(size(k) + size(v) + 2 for k, v in value.items())
        if isinstance(value, list):
            return sum(size(x) + 1 for x in value)
        text = str(value or '')
        return len(enc.encode_ordinary(text)) if enc else (len(text.encode('utf-8')) + 2) // 3

    count = 3
    for message in payload.get('messages', []):
        count += 3 + sum(size(v) + int(k == 'name') for k, v in message.items())
    for key in ('tools', 'response_format'):
        if payload.get(key):
            count += size(json.dumps(payload[key], ensure_ascii=False, separators=(',', ':')))
    return count, tokenizer if enc else 'estimate'


def batch_estimate(content: bytes, provider: dict, model: str) -> dict:
    tokenizer = provider.get('model_settings', {}).get(model, {}).get('tokenizer', '')
    inputs = outputs = 0
    for line in content.splitlines():
        body = json.loads(line)['body']
        requested = int(body.get('max_completion_tokens') or body.get('max_tokens') or 0)
        if requested <= 0 or body.get('n', 1) != 1:
            raise ValueError('预算模式下每行批处理仅支持一份结果，且输出上限必须为正整数')
        inputs += _local_count(body, '' if tokenizer == 'remote' else tokenizer)[0]
        outputs += requested
    return {'input_tokens': inputs, 'output_tokens': outputs}


class TokenMixin:
    if TYPE_CHECKING:
        _config: dict
        _provider: Any
        _chat_candidates: Any
        _prepare_chat: Any
        _managed_post: Any
        _request_owners: dict

    async def _measure(self, provider, payload, consumer):
        model = payload['model']
        tokenizer = provider['model_settings'].get(model, {}).get('tokenizer', '')
        if tokenizer != 'remote':
            count, source = await asyncio.to_thread(_local_count, payload, tokenizer)
            return count, source, False
        base = provider['base_url'].removesuffix('/chat/completions').removesuffix('/responses')
        request, exact = count_request(provider['api_type'], payload)
        async with self._managed_post(
            provider, base + request.path, model=model, consumer_plugin=consumer, operation='count_tokens',
            json=request.body, timeout=aiohttp.ClientTimeout(total=min(self._config['request_timeout'], 30)),
        ) as response:
            if not 200 <= response.status < 300:
                raise AIProviderError(f'HTTP {response.status}: 接口无法完成原生 Token 计数')
            try:
                count = int((await response.json(content_type=None))[request.result_key])
                if count < 0:
                    raise ValueError
            except (TypeError, ValueError, KeyError) as error:
                raise AIProviderError('接口未返回有效的 Token 计数') from error
        return count, 'remote', exact

    async def count_tokens(
        self, messages: list[dict], *, provider_id: str = '', model: str = '', tools: list | None = None,
        max_tokens: int | None = None, system_prompt: str = '', consumer_plugin: str = '',
        task_type: str = '', stream: bool = False, runtime_prompt: str | None = None,
    ) -> dict:
        if not self._config['enabled']:
            raise ValueError('请先启用中央服务和接口')
        if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
            raise ValueError('messages 应为消息数组')
        candidates = self._chat_candidates(
            provider_id, model, None, messages=messages, task_type=task_type, stream=stream, tools=bool(tools),
        )
        if not candidates:
            raise ValueError('没有可用的 AI 接口或模型')
        provider, model = candidates[0]
        if runtime_prompt is not None:
            messages, system_prompt = self._prepare_chat(messages, system_prompt, runtime_prompt, compress=True)
        prefix = [{'role': 'system', 'content': system_prompt}] if system_prompt else []
        payload = {'model': model, 'messages': prefix + messages}
        if tools:
            payload.update(tools=tools, tool_choice='auto')
        count, source, exact = await self._measure(provider, payload, consumer_plugin)
        window = window_for(provider, model)
        remaining = max(0, window - count) if window else None
        limit = max(1, int(max_tokens or self._config['max_tokens']))
        margin = 0 if exact else min(512, window // 32)
        return {'provider_id': provider['id'], 'provider_name': provider['name'], 'model': model,
                'input_tokens': count, 'context_window': window, 'remaining': remaining, 'source': source,
                'exact': exact, 'output_limit': min(max(0, remaining - margin), limit) if remaining is not None else limit}

    async def _fit_tokens(self, provider, payload, run_id):
        model = payload['model']
        window = window_for(provider, model)
        consumer = self._request_owners.get(run_id) or 'admin'
        limited = has_limit(self._config, provider, model, consumer)
        if not window and not limited:
            return 0
        field = 'max_completion_tokens' if 'max_completion_tokens' in payload else 'max_tokens'
        output = int(payload.get(field) or self._config['max_tokens'])
        # 短文本远小于窗口时按 UTF-8 字节上界快速跳过，避免为首次短对话加载分词表。
        if window and not limited and not provider['model_settings'].get(model, {}).get('tokenizer'):
            size = len(json.dumps(payload, ensure_ascii=False).encode())
            if size * 2 + output + 1024 < window:
                return 0
        # 仅修改即将发送的副本，保留系统指令、最近一次用户请求和本轮整组工具结果。
        messages = payload['messages']
        while True:
            count, _, exact = await self._measure(provider, payload, consumer)
            if not window:
                return count
            margin = 0 if exact else min(512, window // 32)
            available = window - count - margin
            if available >= min(output, max(1, window // 4)):
                break
            indexes = [i for i, m in enumerate(messages) if m.get('role') == 'user']
            if len(indexes) < 2 or not self._config['context']['compress_enabled']:
                break
            end = indexes[max(1, len(indexes) // 2)]
            messages = [m for i, m in enumerate(messages) if i >= end or m.get('role') in ('system', 'developer')]
            payload['messages'] = messages
        if available <= 0:
            raise AIProviderError('输入长度超过模型上下文窗口，请缩短当前输入或调整模型窗口')
        payload[field] = min(output, available)
        return count
