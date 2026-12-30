"""原生接口声明。配置校验和运行时路由共同使用，不依赖服务或网络库。"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Endpoint:
    """路径相对服务商的基础 URL。模型名为空时沿用接口模型。"""

    path: str
    model: str = ''


@dataclass(frozen=True)
class NativeCapability:
    """未声明 Gemini 端点时，该能力要求使用兼容接口。"""

    openai: Endpoint
    gemini: Endpoint | None = None
    deferred_usage: bool = False
    label: str = ''


_GENERATE = Endpoint('/models/{model}:generateContent')
_RESPONSES = Endpoint('/responses', 'gpt-4.1-mini')

NATIVE_CAPABILITIES = {
    'embeddings': NativeCapability(
        Endpoint('/embeddings', 'text-embedding-3-small'),
        Endpoint('/models/{model}:batchEmbedContents', 'gemini-embedding-2'),
        label='文本向量',
    ),
    'rerank': NativeCapability(Endpoint('/rerank', 'rerank-v3.5'), label='检索重排'),
    'asr': NativeCapability(Endpoint('/audio/transcriptions', 'gpt-4o-mini-transcribe'), _GENERATE, label='语音转文字'),
    'tts': NativeCapability(
        Endpoint('/audio/speech', 'gpt-4o-mini-tts'),
        Endpoint(_GENERATE.path, 'gemini-2.5-flash-preview-tts'),
        label='文字转语音',
    ),
    'search': NativeCapability(_RESPONSES, _GENERATE, label='联网搜索'),
    'file': NativeCapability(_RESPONSES, _GENERATE, label='文件理解'),
    'batch': NativeCapability(Endpoint('/batches'), deferred_usage=True, label='批处理'),
}

NATIVE_FIELDS = tuple(NATIVE_CAPABILITIES)


def native_catalog() -> dict:
    """向面板提供各协议对应的默认值，缺失的端点表示该协议不可用。"""
    return {
        name: {
            'label': spec.label or name,
            'openai': asdict(spec.openai),
            'gemini': asdict(spec.gemini) if spec.gemini else None,
        }
        for name, spec in NATIVE_CAPABILITIES.items()
    }
