"""在同一个模型上完成对话轮次、工具续问、上下文压缩和完成校验。"""
from __future__ import annotations

import copy
import json
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from .. import routing
from ..inference import apply_inference
from ..policy import AIProviderError, AIServiceError
from ..providers import provider_spec
from ..providers.chat import _message_text, validate_finish
from ..stream_tools import ToolEvents
from ..tokens import window_for
from ..tool_context import ToolContext, context_overflow
from .contracts import AIExecutionIncomplete, CompletionValidator
from .dispatch import execute_calls
from .output import _ResponseFormat, _strip_hidden_reasoning
from .tool_protocol import _strip_tool_protocol, _text_tool_protocol, _tools_parameter_unsupported, _xml_tool_calls


class TurnMixin:
    if TYPE_CHECKING:
        _config: dict
        _observe: Any
        _fallback_format: Any

    async def _complete_candidate(
        self, provider, model, messages, system_prompt, temperature,
        max_tokens, tools, tool_handler, max_tool_rounds, run_id='',
        completion_validator: CompletionValidator | None = None,
        execute_tools: bool = True,
        *, request: Callable[[dict], Awaitable[dict]],
        inference: dict[str, str],
        stream: ToolEvents | None = None,
        output: _ResponseFormat | None = None,
        continuous_tools: bool = False,
        on_context_compact: Callable[[dict], None] | None = None,
        parallel_names: set[str] | None = None,
    ) -> dict:
        payload_messages = copy.deepcopy(messages)
        if system_prompt:
            payload_messages.insert(0, {'role': 'system', 'content': system_prompt})
        payload = {
            'model': model,
            'messages': payload_messages,
            'temperature': self._config['temperature'] if temperature is None else temperature,
            'max_tokens': self._config['max_tokens'] if max_tokens is None else max_tokens,
        }
        protocol = provider_spec(provider.get('api_type', '')).protocol
        if tools:
            payload['tools'] = tools
            payload['tool_choice'] = 'required' if completion_validator is not None else 'auto'
            if parallel_names and protocol.parallel_option:
                payload['parallel_tool_calls'] = True
        if output:
            payload['response_format'] = output.parameter()
        apply_inference(payload, provider, self._config, inference)
        rounds = self._config['max_tool_rounds'] if max_tool_rounds is None else max_tool_rounds
        settings = self._config['context']
        if window := window_for(provider, model):
            settings = {**settings, 'max_tokens': min(window, settings['max_tokens'] or window)}
        context = ToolContext(payload_messages, settings, on_context_compact) if continuous_tools else None
        tool_events: list[dict[str, object]] = []
        round_index = 0
        validation_failures = 0
        while True:
            at_limit = not continuous_tools and round_index >= rounds
            round_index += 1
            if context:
                context.compact(payload)
            # 仅重试模型请求。工具、预执行证据和校验器状态均留在同一次任务内。
            while True:
                try:
                    data = await request(payload)
                    break
                except AIServiceError as error:
                    # 已经投递的增量不可撤回，重试会把前半段再次发送。
                    if stream and stream.visible:
                        raise
                    error_text = str(error).lower()
                    if self._fallback_format(provider, payload, output, error_text):
                        output = None
                        continue
                    if context and context_overflow(error):
                        if not context.compact(payload, forced=True):
                            raise AIExecutionIncomplete(
                                '已压缩历史，当前任务、附件和工具定义仍超过模型上下文，请缩小输入或更换模型。'
                            ) from error
                    elif payload.get('tool_choice') == 'required' and 'tool_choice' in error_text:
                        payload['tool_choice'] = 'auto'
                    elif 'tools' in payload and _tools_parameter_unsupported(error_text):
                        if not tool_events and routing.unsupported(error_text, 'tools'):
                            self._observe(provider, model, tools=False)
                        if output and not output.allow_text:
                            raise
                        payload.pop('response_format', None)
                        output = None
                        payload.pop('tools', None)
                        payload.pop('tool_choice', None)
                        payload.pop('parallel_tool_calls', None)
                        hint = _text_tool_protocol(tools)
                        if system_prompt:
                            payload_messages[0]['content'] += '\n\n' + hint
                        else:
                            payload_messages.insert(0, {'role': 'system', 'content': hint})
                    elif error_text.startswith(('http 400', 'http 422')) and 'max_tokens' in error_text and 'max_tokens' in payload:
                        payload['max_completion_tokens'] = payload.pop('max_tokens')
                    else:
                        raise
            if context:
                usage = data.get('usage') or {}
                used = usage.get('prompt_tokens') or usage.get('input_tokens')
                context.prompt_tokens = used if isinstance(used, int) else 0
            try:
                message = data['choices'][0]['message']
            except (KeyError, IndexError, TypeError) as error:
                raise AIProviderError('接口返回中没有 choices[0].message') from error
            tool_calls = message.get('tool_calls') or []
            raw_content = _message_text(message.get('content'))
            projected = None
            if not tool_calls and not data.get('_streamed') and output and 'response_format' in payload:
                projected = output.feed(raw_content)
            validate_finish(
                data['choices'][0].get('finish_reason'),
                body_complete=bool(projected and output and output.allow_text and output.decoder.text_complete),
            )
            if tool_calls:
                self._observe(provider, model, tools=True)
            # 只在同一模型的工具循环内保留续问所需的原始状态，不混入回复正文。
            reasoning_state = {key: message[key] for key in protocol.continuation_fields if key in message}
            fallback_content = raw_content if output else _strip_hidden_reasoning(raw_content)
            text_protocol = False
            if not tool_calls and not output and not data.get('_streamed'):
                tool_calls, fallback_content = _xml_tool_calls(fallback_content, tools)
                text_protocol = bool(tool_calls)
            if not tool_calls:
                extra = {}
                if data.get('_streamed'):
                    text = raw_content
                    if 'structured' in data:
                        extra['structured'] = data['structured']
                elif output and projected is not None:
                    text = projected
                    extra = output.finish()
                    if output.field or output.plain:
                        text = _strip_hidden_reasoning(text)
                else:
                    text = _strip_tool_protocol(fallback_content, enabled=bool(tools))
                if not text:
                    reason = (data.get('choices') or [{}])[0].get('finish_reason')
                    raise AIProviderError(f'接口返回了空消息（finish_reason={reason}），请检查内容限制或模型类型')
                validation_error = (
                    completion_validator(text, copy.deepcopy(tool_events))
                    if completion_validator is not None else None
                )
                if validation_error:
                    validation_failures += 1
                    if not tools or tool_handler is None or at_limit or (context and validation_failures >= 3):
                        raise AIExecutionIncomplete(str(validation_error))
                    payload['messages'].extend((
                        {'role': 'assistant', 'content': text, **reasoning_state},
                        {
                            'role': 'user',
                            'content': (
                                '[执行校验未通过] ' + str(validation_error)
                                + '\n下一条消息只调用一个能够完成该步骤的工具。'
                                  '收到真实工具结果后再继续下一步，不要输出计划或伪造结果。'
                            ),
                        },
                    ))
                    if 'tools' in payload:
                        payload['tool_choice'] = 'required'
                    if output:
                        output = _ResponseFormat(output.schema, output.field, output.allow_text)
                    continue
                return {
                    'text': text,
                    **extra,
                    'provider_id': provider['id'],
                    'provider_name': provider['name'],
                    'model': model,
                    'usage': data.get('usage') or {},
                    'tool_events': copy.deepcopy(tool_events),
                }
            if not execute_tools:
                return {
                    'text': fallback_content,
                    'tool_calls': copy.deepcopy(tool_calls),
                    'tool_events': [],
                    'provider_id': provider['id'],
                    'provider_name': provider['name'],
                    'model': model,
                    'usage': data.get('usage') or {},
                }
            if tool_handler is None:
                raise AIServiceError('模型请求了不可用工具')
            if at_limit:
                raise AIServiceError('达到工具轮数上限')
            validation_failures = 0
            if len(tool_calls) > 8:
                raise AIProviderError('接口单次返回的工具调用超过 8 个')
            if text_protocol:
                payload['messages'].append({
                    'role': 'assistant',
                    'content': fallback_content or '[请求执行工具]',
                    **reasoning_state,
                })
            else:
                payload['messages'].append({
                    'role': 'assistant',
                    'content': fallback_content or '',
                    'tool_calls': tool_calls,
                    **reasoning_state,
                })
            completed = await execute_calls(tool_calls, tool_handler, parallel_names)
            text_results = []
            for call, function_name, arguments, result in completed:
                tool_events.append({
                    'id': str(call.get('id') or ''),
                    'name': function_name,
                    'arguments': copy.deepcopy(arguments),
                    'result': copy.deepcopy(result),
                })
                serialized = json.dumps(result, ensure_ascii=False, default=str)[:12000]
                if text_protocol:
                    text_results.append(f'[工具 {function_name} 执行结果]\n{serialized}')
                else:
                    payload['messages'].append({
                        'role': 'tool',
                        'tool_call_id': str(call.get('id') or ''),
                        'name': function_name,
                        'content': serialized,
                    })
            if context and context.repeating(tool_events[-len(tool_calls):]):
                raise AIExecutionIncomplete('模型反复请求相同操作且结果没有变化，已停止重复执行。')
            if text_protocol:
                payload['messages'].append({
                    'role': 'user',
                    'content': (
                        '\n\n'.join(text_results)
                        + '\n请基于真实结果继续；需要更多信息时继续使用同一 XML 工具协议。'
                    ),
                })
            if 'tools' in payload:
                payload['tool_choice'] = 'auto'
