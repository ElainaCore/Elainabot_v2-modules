"""从同一份模型输出中增量读取正文字段，结束时验证完整 JSON 对象。"""
from __future__ import annotations

import json
import re

from jsonschema import Draft202012Validator, SchemaError, ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable

_HIGH_SURROGATE = re.compile(r'\\u[dD][89aAbB][0-9a-fA-F]{2}')


def _object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('结构化输出含重复字段')
    return result


class StructuredOutput:
    """只转发指定的顶层字符串，不把其他字段、JSON 标点或未完成的转义发给用户。"""

    def __init__(self, schema: dict, text_field: str = ''):
        if not isinstance(schema, dict) or not isinstance(text_field, str):
            raise ValueError('结构化输出需要 JSON Schema 对象和字符串字段名')
        try:
            Draft202012Validator.check_schema(schema)
            # 使用不带远程检索器的注册表，允许引用本对象中的 $defs。
            self._validator = Draft202012Validator(schema, registry=Registry())
        except (SchemaError, TypeError, ValueError, RecursionError):
            raise ValueError('结构化输出的 JSON Schema 无效') from None
        self._field = text_field
        self._chunks: list[str] = []
        self._text: list[str] = []
        self._complete = False
        self._depth = 0
        self._key: str | None = None
        self._key_chars: list[str] = []
        self._string = ''
        self._pending = ''
        self._scan = bool(text_field)

    @property
    def text(self) -> str:
        return ''.join(self._text)

    @property
    def text_complete(self) -> bool:
        return self._complete

    def feed(self, chunk: str) -> str:
        self._chunks.append(chunk)
        if not self._scan or not chunk:
            return ''
        visible: list[str] = []
        try:
            self._read(self._pending + chunk, visible)
        except ValueError:
            # 增量不再可信。统一由 finish 处理无效输出，避免回显原始数据。
            self._scan = False
        delta = ''.join(visible)
        if delta:
            self._text.append(delta)
        return delta

    def _read(self, data: str, visible: list[str]) -> None:
        self._pending = ''
        pos = 0
        while pos < len(data):
            ch = data[pos]
            pos += 1
            if self._string:
                if ch == '"':
                    if self._string == 'text':
                        self._complete = True
                        self._scan = False
                        return
                    if self._string == 'key':
                        self._key = ''.join(self._key_chars)
                        self._key_chars.clear()
                    self._string = ''
                    continue
                if ch == '\\':
                    start = pos - 1
                    # 高代理项和随后的低代理项一起交给 JSON 解码，最多暂存 11 个字符。
                    size = 6 if data.startswith('u', pos) else 2
                    if _HIGH_SURROGATE.match(data, start):
                        size = 12
                    pos = start + size
                    if pos > len(data):
                        self._pending = data[start:]
                        return
                    ch = json.loads('"' + data[start:pos] + '"')
                    ch.encode('utf-8')
                elif ch < ' ' or '\ud800' <= ch <= '\udfff':
                    raise ValueError('JSON 字符串无效')
                if self._string == 'key':
                    self._key_chars.append(ch)
                elif self._string == 'text':
                    visible.append(ch)
                continue

            if ch in ' \t\r\n':
                continue
            if self._depth == 0 and ch != '{':
                raise ValueError('结构化输出须为对象')
            if ch in '{[':
                self._depth += 1
            elif ch in '}]':
                self._depth -= 1
                if self._depth == 0:
                    self._scan = False
                    return
            elif ch == ',' and self._depth == 1:
                self._key = None
            elif ch == '"':
                if self._depth == 1 and self._key is None:
                    self._string = 'key'
                elif self._depth == 1 and self._key == self._field:
                    self._string = 'text'
                else:
                    self._string = 'skip'

    def finish(self) -> dict:
        try:
            value = json.loads(''.join(self._chunks), object_pairs_hook=_object)
            if not isinstance(value, dict):
                raise ValueError('结构化输出须为对象')
            # Python 默认接受 NaN、Infinity 和孤立代理项，禁止它们流入下游请求。
            json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
            self._validator.validate(value)
            if self._field and (not self._complete or value.get(self._field) != self.text):
                raise ValueError('结构化输出缺少完整的正文字段')
        except (ValueError, TypeError, RecursionError, ValidationError, Unresolvable):
            raise ValueError('模型未返回符合 JSON Schema 的完整对象') from None
        return value
