"""服务商目录。配置校验、面板、模型发现与聊天请求共用同一组定义。"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import quote

from .chat import ChatProtocol, CountRequest
from .gemini import GeminiProtocol
from .responses import ResponsesProtocol

_PROVIDER_PATH_DEFAULTS = {
    'chat_path': '/chat/completions',
    'models_path': '/models',
    'image_path': '/images/generations',
    'image_edit_path': '/images/edits',
}

_CHAT = ChatProtocol()
_RESPONSES = ResponsesProtocol()


@dataclass(frozen=True)
class ProviderSpec:
    label: str
    base_url: str = ''
    protocol: ChatProtocol = _CHAT
    image_path: str = _PROVIDER_PATH_DEFAULTS['image_path']
    stream_usage: bool = False


PROVIDERS = MappingProxyType({
    'openai': ProviderSpec('OpenAI', 'https://api.openai.com/v1', stream_usage=True),
    'openai_compatible': ProviderSpec('OpenAI 兼容 / 中转', stream_usage=True),
    'openai_responses': ProviderSpec('OpenAI Responses', 'https://api.openai.com/v1', _RESPONSES),
    'gemini': ProviderSpec('Gemini 原生', 'https://generativelanguage.googleapis.com/v1beta', GeminiProtocol()),
    'gemini_openai': ProviderSpec('Gemini OpenAI 兼容', 'https://generativelanguage.googleapis.com/v1beta/openai'),
    'grok': ProviderSpec('Grok / xAI', 'https://api.x.ai/v1'),
    'agnes': ProviderSpec('Agnes'),
    'novelai': ProviderSpec('NovelAI', 'https://image.novelai.net', image_path='/ai/generate-image'),
    'jimeng2api': ProviderSpec('Jimeng2API'),
    'z_image_gitee': ProviderSpec('Z-Image Gitee'),
})
PROVIDER_TYPES = frozenset(PROVIDERS)


def provider_spec(api_type: str) -> ProviderSpec:
    return PROVIDERS.get(api_type, PROVIDERS['openai_compatible'])


def provider_paths(api_type: str) -> dict[str, str]:
    spec = provider_spec(api_type)
    return {**_PROVIDER_PATH_DEFAULTS, 'chat_path': spec.protocol.chat_path, 'image_path': spec.image_path}


def count_request(api_type: str, payload: dict) -> tuple[CountRequest, bool]:
    request = provider_spec(api_type).protocol.count_request(payload)
    # Chat 兼容接口沿用 Responses 计数。两种消息包装不同，结果标为估算。
    if request is None:
        return _RESPONSES.count_request(payload), False
    return request, True


def provider_catalog() -> dict:
    """只提供编辑表单所需的静态元数据，每次生成独立快照。"""
    return {
        key: {'label': spec.label, 'base_url': spec.base_url, 'paths': provider_paths(key)}
        for key, spec in PROVIDERS.items()
    }


def _provider_endpoint(provider: dict, key: str, *, model: str = '') -> str:
    base = str(provider.get('base_url') or '').rstrip('/')
    path = str(provider.get(key) or provider_paths(provider.get('api_type', ''))[key]).strip()
    path = path.replace('{model}', quote(model, safe=''))
    for suffix in ('/chat/completions', '/responses'):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
    return base + '/' + path.lstrip('/')


def _provider_headers(provider: dict, *, content_type: str = '') -> dict:
    headers = {'Accept': 'application/json'}
    if content_type:
        headers['Content-Type'] = content_type
    api_key = str(provider.get('api_key') or '')
    headers.update(provider_spec(provider.get('api_type', '')).protocol.authorize(api_key))
    return headers


def _provider_payload(provider: dict, payload: dict) -> dict:
    return provider_spec(provider.get('api_type', '')).protocol.encode(payload)
