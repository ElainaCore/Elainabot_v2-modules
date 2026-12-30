"""解析 HTTP JSON、SSE 和 NDJSON 外层帧。事件内容由选定的协议处理。"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Callable

import aiohttp

from .. import routing
from ..policy import AIProviderError
from ..stream_tools import ToolCallStream
from . import provider_spec
from .chat import _message_text, completion_message, validate_finish


async def _stream_parts(
    response: aiohttp.ClientResponse, api_type: str, calls: ToolCallStream | None = None,
    observations: dict | None = None, *, body_complete: Callable[[], bool] | None = None,
) -> AsyncGenerator[tuple[str, dict], None]:
    """统一各协议的增量和用量。部分网关即便请求流式也只返回一个 JSON 响应。"""
    protocol = provider_spec(api_type).protocol
    content_type = response.headers.get('Content-Type', '').lower()
    if 'event-stream' not in content_type and 'ndjson' not in content_type:
        try:
            data = json.loads(await response.text())
        except json.JSONDecodeError as error:
            raise AIProviderError('stream response was not valid JSON') from error
        if not isinstance(data, dict) or data.get('error'):
            raise AIProviderError('流式接口返回错误或无效对象')
        try:
            if observations is not None and routing.has_reasoning(data):
                observations['reasoning'] = True
            data = protocol.decode(data)
            message = completion_message(data)
            reason = data['choices'][0].get('finish_reason') or ''
            if calls is not None and message.get('tool_calls'):
                calls.chat(message, reason or 'stop')
                for key in protocol.native_fields:
                    if key in message:
                        calls.state[key] = message[key]
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            raise AIProviderError('无效的流式接口 JSON 响应') from error
        yield _message_text(message.get('content')), data.get('usage') or {}
        validate_finish(reason, body_complete=bool(body_complete and body_complete()))
        return

    if calls is not None:
        calls.sse = True
    received_text = False
    reason = ''
    done = False
    async for raw_line in response.content:
        line = raw_line.decode('utf-8', errors='replace').strip()
        if not line or line.startswith((':', 'event:', 'id:', 'retry:')):
            continue
        line = line.removeprefix('data:').strip()
        if not line:
            continue
        if line == '[DONE]':
            done = True
            if calls is not None:
                calls.finished = True
            break
        try:
            event = json.loads(line)
        except json.JSONDecodeError as error:
            raise AIProviderError('流式响应包含无效 JSON 分片') from error
        if not isinstance(event, dict):
            raise AIProviderError('无效的流式响应事件')
        if event.get('error') or event.get('type') in {'error', 'response.failed'}:
            raise AIProviderError(str(event.get('error') or '模型流式响应失败')[:300])
        try:
            if observations is not None and 'reasoning' not in observations and routing.has_reasoning(event.get('response') or event):
                observations['reasoning'] = True
            reason = protocol.finish_reason(event) or reason
            part = protocol.event(event, calls, received_text)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            raise AIProviderError('无效的流式响应分片') from exc
        if part is None:
            continue
        if not isinstance(part.usage, dict):
            raise AIProviderError('无效的流式用量')
        received_text |= bool(part.text)
        yield part.text, part.usage
        if part.final:
            if event.get('type') == 'response.incomplete':
                detail = ((event.get('response') or {}).get('incomplete_details') or {}).get('reason')
                validate_finish(detail or 'length', body_complete=bool(body_complete and body_complete()))
            return
    # 只允许显式请求了正文降级、正文字段已完整闭合的请求丢弃缺失的附加字段。
    complete = bool(body_complete and body_complete())
    validate_finish(reason, body_complete=complete)
    if complete:
        return
    if protocol.requires_final_event:
        raise AIProviderError('Responses 流缺少结束事件')
    if not done and not reason:
        raise AIProviderError('流式响应中断，缺少结束标记')
