"""中央 AI 原生能力的兼容入口。各能力通过 NativeClient 共享路由和请求管理。"""
from __future__ import annotations

from . import native_store as store
from .accounting import counts, has_limit
from .native_features.batch import BatchMixin, _batch_input, _batch_output, _remote_id
from .native_features.catalog import NATIVE_CAPABILITIES, NATIVE_FIELDS
from .native_features.client import _Route
from .native_features.generation import GenerationMixin
from .native_features.payloads import (
    _MB,
    _consumer,
    _file_info,
    _gemini_candidate,
    _gemini_request,
    _generation,
    _text,
    _upload,
    _usage,
)
from .native_features.retrieval import RetrievalMixin
from .native_features.speech import SpeechMixin, _wav
from .policy import AIProviderError, classify

# 对旧调用保留原生模块中已有的工具函数和默认值。路由只读取 catalog 声明。
_DEFAULTS = {key: (item.openai.path, item.openai.model) for key, item in NATIVE_CAPABILITIES.items()}
__all__ = [
    'NativeMixin', 'NATIVE_CAPABILITIES', 'NATIVE_FIELDS', 'AIProviderError', 'classify',
    'counts', 'has_limit', 'store', '_DEFAULTS', '_MB', '_Route', '_batch_input', '_batch_output',
    '_consumer', '_file_info', '_gemini_candidate', '_gemini_request', '_generation',
    '_remote_id', '_text', '_upload', '_usage', '_wav',
]


class NativeMixin(RetrievalMixin, SpeechMixin, GenerationMixin, BatchMixin):
    """所有原生能力均显式调用。调用方传入的 provider_id 和 model 优先于管理面板。"""
