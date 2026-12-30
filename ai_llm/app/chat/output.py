"""提取可见正文并校验结构化输出。"""
from __future__ import annotations

import re

from ..policy import AIProviderError
from ..structured import StructuredOutput

_HIDDEN_REASONING_TAGS = {'analysis', 'reasoning', 'think', 'thinking'}
_XML_TAG_PATTERN = re.compile(r'<\s*(/?)\s*([a-z][\w:-]*)\b[^>]*>', re.IGNORECASE)


class _HiddenReasoningFilter:
    """Remove model reasoning tags without leaking split streaming chunks."""

    def __init__(self):
        self._buffer = ''
        self._hidden_tag = ''

    def feed(self, value: str) -> str:
        self._buffer += str(value or '')
        visible = []
        while self._buffer:
            tag_start = self._buffer.find('<')
            if tag_start < 0:
                if not self._hidden_tag:
                    visible.append(self._buffer)
                self._buffer = ''
                break
            if tag_start:
                if not self._hidden_tag:
                    visible.append(self._buffer[:tag_start])
                self._buffer = self._buffer[tag_start:]
            tag_end = self._buffer.find('>')
            if tag_end < 0:
                break
            token = self._buffer[:tag_end + 1]
            match = _XML_TAG_PATTERN.fullmatch(token)
            self._buffer = self._buffer[tag_end + 1:]
            if match and match.group(2).casefold() in _HIDDEN_REASONING_TAGS:
                tag = match.group(2).casefold()
                if match.group(1):
                    if self._hidden_tag == tag:
                        self._hidden_tag = ''
                elif not token.rstrip().endswith('/>'):
                    self._hidden_tag = tag
                continue
            if not self._hidden_tag:
                visible.append(token)
        return ''.join(visible)

    def finish(self) -> str:
        value = self._buffer if not self._hidden_tag else ''
        self._buffer = ''
        self._hidden_tag = ''
        return value


def _strip_hidden_reasoning(content: str) -> str:
    output_filter = _HiddenReasoningFilter()
    return (output_filter.feed(content) + output_filter.finish()).strip()


class _ResponseFormat:
    """一次模型候选的原生 Schema、正文投影和可选的纯文本兼容策略。"""

    def __init__(self, schema: dict, text_field: str, allow_text_fallback: bool):
        self.decoder = StructuredOutput(schema, text_field)
        self.schema = schema
        self.field = text_field
        self.allow_text = allow_text_fallback
        self.plain = False
        self.started = False
        self._prefix: _HiddenReasoningFilter | None = None

    def parameter(self) -> dict:
        return {
            'type': 'json_schema',
            'json_schema': {'name': 'structured_response', 'strict': True, 'schema': self.schema},
        }

    def feed(self, chunk: str) -> str:
        # 兼容在 JSON 前返回 <think> 的接口，先剥离前置思考再判断是否为纯文本。
        if not self.started and chunk.lstrip().startswith('<') and self._prefix is None:
            self._prefix = _HiddenReasoningFilter()
        if self._prefix is not None:
            chunk = self._prefix.feed(chunk)
        if not self.started:
            if not chunk.strip():
                return ''
            self.started = True
            # 部分兼容接口静默忽略格式参数，避免把 JSON 或代码框当作正文回显。
            if self.allow_text and not chunk.lstrip().startswith(('{', '[', '`')):
                self.plain = True
        if self.plain:
            return chunk
        text = self.decoder.feed(chunk)
        return text if self.field else chunk

    def finish(self) -> dict:
        if self.plain:
            return {}
        try:
            return {'structured': self.decoder.finish()}
        except ValueError as error:
            # 正文已经完整，但模型输出上限可能截断后面的可选信息。
            if self.allow_text and self.decoder.text_complete:
                return {}
            raise AIProviderError(str(error)) from error
