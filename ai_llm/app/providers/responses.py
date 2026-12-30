"""OpenAI Responses 与内部聊天消息间的转换。"""
from __future__ import annotations

from ..stream_tools import ToolCallStream
from .chat import ChatProtocol, CountRequest, StreamPart, _message_text


def _responses_payload(payload: dict) -> dict:
    items = []
    for message in payload.get('messages', []):
        if message.get('role') == 'assistant' and message.get('_response_output'):
            # store=False，工具续问必须按原顺序回传模型返回的推理和调用项。
            items.extend(message['_response_output'])
            continue
        if message.get('role') == 'tool':
            items.append({'type': 'function_call_output', 'call_id': message['tool_call_id'], 'output': _message_text(message.get('content'))})
            continue
        if message.get('content'):
            content = message['content']
            if isinstance(content, list):
                converted = []
                for part in content:
                    if part.get('type') == 'image_url':
                        image = part['image_url']
                        converted.append({
                            'type': 'input_image', 'image_url': image['url'],
                            'detail': image.get('detail', 'auto'),
                        })
                    else:
                        converted.append({
                            'type': 'output_text' if message['role'] == 'assistant' else 'input_text',
                            'text': part.get('text', ''),
                        })
                content = converted
            items.append({'role': message['role'], 'content': content})
        for call in message.get('tool_calls') or []:
            items.append({'type': 'function_call', 'call_id': call['id'], **call['function']})
    result = {'model': payload['model'], 'input': items, 'store': False,
              'max_output_tokens': payload.get('max_completion_tokens', payload.get('max_tokens'))}
    if 'temperature' in payload:
        result['temperature'] = payload['temperature']
    if 'reasoning_effort' in payload:
        result['reasoning'] = {'effort': payload['reasoning_effort']}
    elif 'reasoning' in payload:
        result['reasoning'] = payload['reasoning']
    if 'service_tier' in payload:
        result['service_tier'] = payload['service_tier']
    if 'response_format' in payload:
        result['text'] = {'format': {'type': 'json_schema', **payload['response_format']['json_schema']}}
    for key in ('prompt_cache_key', 'prompt_cache_retention', 'parallel_tool_calls'):
        if key in payload:
            result[key] = payload[key]
    if payload.get('stream'):
        result['stream'] = True
    if payload.get('tools'):
        result['tools'] = [{'type': 'function', **tool['function']} for tool in payload['tools']]
        result['tool_choice'] = payload.get('tool_choice', 'auto')
    return result


def _responses_to_chat(data: dict) -> dict:
    text, calls = [], []
    for item in data.get('output') or []:
        if item.get('type') == 'message':
            text.append(_message_text(item.get('content')))
        elif item.get('type') == 'function_call':
            calls.append({'id': item['call_id'], 'type': 'function', 'function': {
                'name': item['name'], 'arguments': item.get('arguments', '{}')}})
    usage = data.get('usage') or {}
    message: dict = {'role': 'assistant', 'content': ''.join(text), 'tool_calls': calls}
    if calls:
        message['_response_output'] = data['output']
    reason = data.get('status') or 'completed'
    if reason == 'completed':
        reason = 'stop'
    elif reason == 'incomplete':
        detail = (data.get('incomplete_details') or {}).get('reason')
        reason = 'length' if detail in (None, 'max_output_tokens') else detail
    return {'choices': [{'message': message, 'finish_reason': reason}],
            'usage': {**usage, 'prompt_tokens': usage.get('input_tokens', 0), 'completion_tokens': usage.get('output_tokens', 0)}}


class ResponsesProtocol(ChatProtocol):
    chat_path = '/responses'
    requires_final_event = True
    native_fields = ('_response_output',)
    encode = staticmethod(_responses_payload)
    decode = staticmethod(_responses_to_chat)

    def count_request(self, payload: dict) -> CountRequest:
        fields = ('model', 'input', 'tools', 'tool_choice', 'text', 'reasoning', 'instructions')
        body = {k: v for k, v in self.encode(payload).items() if k in fields}
        return CountRequest('/responses/input_tokens', body, 'input_tokens')

    def event(self, data: dict, calls: ToolCallStream | None, received_text: bool) -> StreamPart | None:
        if calls is not None:
            calls.responses(data)
        kind = data.get('type')
        if kind == 'response.output_text.delta':
            return StreamPart(str(data.get('delta') or ''), {})
        if kind in ('response.completed', 'response.incomplete'):
            final = self.decode(data.get('response') or {})
            content = final['choices'][0]['message']['content']
            return StreamPart('' if received_text else content, final['usage'], final=True)
        return None
