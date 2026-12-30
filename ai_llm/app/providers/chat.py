"""聊天协议适配器。请求体、返回值和流片段均以 Chat 格式作为内部表示。"""
from __future__ import annotations

import copy
from typing import NamedTuple

from ..policy import AIProviderError
from ..stream_tools import ToolCallStream


def validate_finish(reason: str, *, body_complete: bool = False) -> None:
    """正文完整时只允许附加字段因长度限制而缺失。"""
    if not reason:
        return
    normalized = str(reason).casefold()
    if normalized in ('stop', 'tool_calls', 'function_call', 'end_turn'):
        return
    if body_complete and normalized in ('length', 'max_tokens', 'max_output_tokens'):
        return
    raise AIProviderError(f'模型响应未完成（结束原因 {reason}）')


def completion_message(data: dict) -> dict:
    """校验普通 JSON 和流式网关退回的单个 JSON，避免无效调用进入工具循环。"""
    choices = data.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AIProviderError('接口未返回有效的 choices')
    message = choices[0].get('message')
    if not isinstance(message, dict) or not isinstance(data.get('usage') or {}, dict):
        raise AIProviderError('接口返回的 message 或 usage 无效')
    calls = message.get('tool_calls') or []
    if not isinstance(calls, list):
        raise AIProviderError('工具调用必须是数组')
    ids = set()
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get('function'), dict):
            raise AIProviderError('工具调用缺少函数定义')
        identifier = call.get('id')
        if not isinstance(identifier, str) or not identifier.strip() or not call['function'].get('name'):
            raise AIProviderError('工具调用缺少 ID 或名称')
        if identifier in ids:
            raise AIProviderError('工具调用 ID 重复')
        ids.add(identifier)
    return message


def _message_text(content) -> str:
    if isinstance(content, list):
        return ''.join(
            str(item.get('text') or '') for item in content
            if isinstance(item, dict) and item.get('type', 'text') in {'text', 'input_text', 'output_text'}
        )
    return str(content or '')


def _adapt_chat_payload(provider: dict, payload: dict) -> dict:
    result = copy.deepcopy(payload)
    model = str(result.get('model') or '').lower().split('/')[-1]
    reasoning = model.startswith(('o1', 'o3', 'o4', 'gpt-5', 'gpt-6'))
    if (provider.get('api_type') == 'openai' or reasoning) and 'max_tokens' in result:
        result['max_completion_tokens'] = result.pop('max_tokens')
    if reasoning:
        result.pop('temperature', None)
    if model.startswith(('glm-', 'kimi-k2.')) and result.get('tool_choice') == 'required':
        result['tool_choice'] = 'auto'
    return result


class StreamPart(NamedTuple):
    text: str
    usage: dict
    final: bool = False


class CountRequest(NamedTuple):
    path: str
    body: dict
    result_key: str


class ChatProtocol:
    """无状态协议。每次调用的分片、工具和推理状态由调用方持有。"""

    chat_path = '/chat/completions'
    parallel_option = True
    requires_final_event = False
    native_fields: tuple[str, ...] = ()

    @property
    def continuation_fields(self) -> tuple[str, ...]:
        return ('reasoning_content', 'reasoning_details', 'encrypted_content', *self.native_fields)

    def authorize(self, api_key: str) -> dict:
        return {'Authorization': 'Bearer ' + api_key} if api_key else {}

    def stream_url(self, endpoint: str) -> str:
        return endpoint

    def count_request(self, payload: dict) -> CountRequest | None:
        """协议没有原生计数接口时，交给兼容计数逻辑处理。"""
        return None

    def models(self, payload: dict) -> tuple[list, list[str]]:
        rows = payload.get('data', [])
        return rows, sorted({
            str(item.get('id')).strip() for item in rows
            if isinstance(item, dict) and item.get('id')
        })

    def encode(self, payload: dict) -> dict:
        return payload

    def decode(self, data: dict) -> dict:
        return data

    def finish_reason(self, data: dict) -> str:
        choice = (data.get('choices') or [{}])[0] or {}
        return choice.get('finish_reason') or ''

    def event(self, data: dict, calls: ToolCallStream | None, received_text: bool) -> StreamPart | None:
        choice = (data.get('choices') or [{}])[0] or {}
        delta = choice.get('delta') or {}
        if calls is not None:
            calls.chat(delta, choice.get('finish_reason'))
        return StreamPart(_message_text(delta.get('content')), data.get('usage') or {})
