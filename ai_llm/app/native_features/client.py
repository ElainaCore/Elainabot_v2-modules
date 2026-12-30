"""根据统一能力声明选择路由，通过 AIService 的连接、凭据和额度管理发送请求。"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import aiohttp

from ..policy import AIProviderError, classify
from .catalog import NATIVE_CAPABILITIES
from .payloads import _MB, _text, _usage


@dataclass(frozen=True)
class _Route:
    provider: dict
    model: str
    operation: str
    consumer: str
    base: str
    endpoint: str

    @property
    def gemini(self) -> bool:
        return self.provider.get('api_type') == 'gemini'

    @property
    def path(self) -> str:
        return self.endpoint.removeprefix(self.base)

    def result(self, **values) -> dict:
        return {'provider_id': self.provider['id'], 'model': self.model, **values}


class NativeClient:
    """各能力共用的服务方法。状态、生命周期和连接池由 AIService 管理。"""

    if TYPE_CHECKING:
        _native_dir: str
        _config: dict
        _provider: Any
        _managed_post: Any
        _native_usage: Any
        _response_key: Any
        _ledger: Any

    def _route(
        self, operation: str, consumer: str, provider_id: str, model: str, *, path: str | None = None,
    ) -> _Route:
        if not self._config['enabled']:
            raise RuntimeError('中央 AI 模块未启用')
        settings = self._config.get('native', {}).get(operation, {})
        provider = self._provider(provider_id or settings.get('provider_id', ''))
        if not provider:
            raise ValueError('接口不存在或未启用')
        capability = NATIVE_CAPABILITIES[operation]
        defaults = capability.gemini if provider.get('api_type') == 'gemini' else capability.openai
        if defaults is None:
            raise ValueError(f'{operation} 需要配置兼容的独立接口')
        chosen = _text(model or settings.get('model') or defaults.model or provider.get('model'), '模型名', 256)
        if chosen in provider.get('disabled_models', []):
            raise ValueError('所选模型已停用')
        base = str(provider['base_url']).rstrip('/')
        base = base.removesuffix('/chat/completions').removesuffix('/responses')
        # 旧版数据库中没有路径。仅当扩展配置仍指向原接口时，才尝试使用它的配置路径。
        if path is None or (not path and provider_id == (settings.get('provider_id') or self._config['active_provider'])):
            path = settings.get('path')
        path = (path or defaults.path).replace('{model}', quote(chosen, safe=''))
        if (not path.startswith('/') or path.startswith('//') or urlsplit(path).netloc
                or any(c in path for c in ('?', '#', '\\', '\r', '\n')) or '..' in path.split('/')):
            raise ValueError('原生能力路径必须为同一接口下的相对路径')
        return _Route(provider, chosen, operation, consumer, base, base + path)

    async def _native_call(
        self, route: _Route, *, endpoint: str = '', key_id: str = '', method: str = 'POST',
        raw: bool = False, limit: int = 32 * _MB, on_json: Callable[[dict, str], None] | None = None,
        **kwargs,
    ) -> tuple[Any, str, str]:
        """统一限制响应大小；正文、音频及含用户输入的上游错误均不写入日志。"""
        async with self._managed_post(
            route.provider, endpoint or route.endpoint, model=route.model, operation=route.operation,
            consumer_plugin=route.consumer, method=method, key_id=key_id, allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=self._config['request_timeout']), **kwargs,
        ) as response:
            if not 200 <= response.status < 300:
                # 限流等原因可从传输层已经读取的响应判断。只对外提供分类，避免暴露上游回显。
                reason = ''
                if response.status in (400, 401, 402, 403, 429):
                    reason = (await response.text(errors='replace'))[:1500]
                category = classify(f'HTTP {response.status}: {reason}')
                raise AIProviderError(f'HTTP {response.status}: {route.operation} {category}')
            body = bytearray()
            async for part in response.content.iter_chunked(65536):
                if len(body) + len(part) > limit:
                    raise AIProviderError(f'{route.operation} 接口响应过大')
                body.extend(part)
            key = self._response_key(response)
            deferred = NATIVE_CAPABILITIES[route.operation].deferred_usage
            if raw:
                if not deferred:
                    await self._native_usage(route.provider, route.model, route.operation, route.consumer, {})
                return bytes(body), key, response.content_type
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                raise AIProviderError(f'{route.operation} 接口返回无效 JSON') from None
            if not isinstance(data, dict) or data.get('error'):
                raise AIProviderError(f'{route.operation} 接口未返回有效结果')
            if on_json is not None:
                # 在传输层释放额度预留前，允许异步任务登记所属的预留。
                on_json(data, response._llm_hold)
            if not deferred:
                await self._native_usage(route.provider, route.model, route.operation, route.consumer, _usage(data))
            return data, key, response.content_type
