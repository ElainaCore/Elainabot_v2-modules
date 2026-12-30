"""Gemini 原生消息、工具签名和流式结果转换。"""
from __future__ import annotations

import json
import re
import uuid
from urllib.parse import quote

from ..policy import AIProviderError
from ..stream_tools import ToolCallStream
from .chat import ChatProtocol, CountRequest, StreamPart, _message_text


def _openai_to_gemini(payload: dict) -> dict:
    contents, system_parts, call_names = [], [], {}
    native_call_ids: set[str] = set()
    for message in payload.get('messages') or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get('role') or 'user')
        if role == 'system':
            text = _message_text(message.get('content'))
            if text:
                system_parts.append({'text': text})
            continue
        parts: list[dict[str, object]] = []
        if role == 'assistant':
            if message.get('_gemini_parts'):
                # 保留每个签名在原始分块中的位置，包括并行函数调用。
                for call in message.get('tool_calls') or []:
                    call_names[call['id']] = call['function']['name']
                native_call_ids.update(
                    part['functionCall']['id'] for part in message['_gemini_parts']
                    if (part.get('functionCall') or {}).get('id')
                )
                contents.append({'role': 'model', 'parts': message['_gemini_parts']})
                continue
            text = _message_text(message.get('content'))
            if text:
                parts.append({'text': text})
            for call in message.get('tool_calls') or []:
                function = call.get('function') or {}
                name = str(function.get('name') or '')
                if not name:
                    continue
                try:
                    arguments = json.loads(function.get('arguments') or '{}')
                except (TypeError, json.JSONDecodeError):
                    arguments = {}
                call_names[str(call.get('id') or '')] = name
                parts.append({'functionCall': {'name': name, 'args': arguments}})
            if parts:
                contents.append({'role': 'model', 'parts': parts})
            continue
        if role == 'tool':
            name = str(message.get('name') or call_names.get(str(message.get('tool_call_id') or '')) or 'tool')
            value = message.get('content')
            try:
                response = json.loads(value) if isinstance(value, str) else value
            except json.JSONDecodeError:
                response = {'result': str(value or '')}
            if not isinstance(response, dict):
                response = {'result': response}
            result_part = {'name': name, 'response': response}
            if message.get('tool_call_id') in native_call_ids:
                result_part['id'] = message['tool_call_id']
            contents.append({'role': 'user', 'parts': [{'functionResponse': result_part}]})
            continue
        value = message.get('content')
        if isinstance(value, list):
            for part in value:
                if part.get('type') == 'image_url':
                    url = str((part.get('image_url') or {}).get('url') or '')
                    match = re.fullmatch(r'data:(image/[\w.+-]+);base64,([A-Za-z0-9+/=\r\n]+)', url)
                    if not match:
                        raise AIProviderError('Gemini 原生图片输入需使用 base64 data URL')
                    parts.append({'inlineData': {'mimeType': match[1], 'data': match[2]}})
                elif part.get('type') in {'text', 'input_text'} and part.get('text'):
                    parts.append({'text': str(part['text'])})
        elif value:
            parts.append({'text': str(value)})
        if parts:
            contents.append({'role': 'user', 'parts': parts})
    generation = {
        'temperature': payload.get('temperature'),
        'maxOutputTokens': payload.get('max_tokens', payload.get('max_completion_tokens')),
        'thinkingConfig': payload.get('thinkingConfig'),
    }
    if 'response_format' in payload:
        generation['responseMimeType'] = 'application/json'
        generation['responseJsonSchema'] = payload['response_format']['json_schema']['schema']
    result: dict[str, object] = {
        'contents': contents or [{'role': 'user', 'parts': [{'text': ''}]}],
        'generationConfig': {key: value for key, value in generation.items() if value is not None},
    }
    if 'service_tier' in payload:
        result['serviceTier'] = payload['service_tier']
    if system_parts:
        result['systemInstruction'] = {'parts': system_parts}
    declarations = []
    for tool in payload.get('tools') or []:
        function = tool.get('function') or {}
        name = str(function.get('name') or '')
        if name:
            declarations.append({
                'name': name,
                'description': str(function.get('description') or ''),
                'parameters': function.get('parameters') or {'type': 'object', 'properties': {}},
            })
    if declarations:
        result['tools'] = [{'functionDeclarations': declarations}]
        mode = 'ANY' if payload.get('tool_choice') == 'required' else 'AUTO'
        result['toolConfig'] = {'functionCallingConfig': {'mode': mode}}
    return result


def _gemini_to_openai(payload: dict) -> dict:
    candidates = payload.get('candidates') or []
    parts = ((candidates[0].get('content') or {}).get('parts') or []) if candidates else []
    text_parts, tool_calls = [], []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get('text') is not None and not part.get('thought'):
            text_parts.append(str(part.get('text') or ''))
        call = part.get('functionCall')
        if isinstance(call, dict) and call.get('name'):
            if 'partialArgs' in call or call.get('willContinue'):
                raise ValueError('Gemini 工具参数尚未完整返回')
            tool_calls.append({
                'id': call.get('id') or f'gemini_{uuid.uuid4().hex}', 'type': 'function',
                'function': {
                    'name': str(call['name']),
                    'arguments': json.dumps(call.get('args') or {}, ensure_ascii=False),
                },
            })
    usage = payload.get('usageMetadata') or {}
    message: dict[str, object] = {'role': 'assistant', 'content': ''.join(text_parts)}
    if tool_calls:
        message['tool_calls'] = tool_calls
        message['_gemini_parts'] = parts
    reason = candidates[0].get('finishReason') if candidates else None
    if not reason or reason == 'STOP':
        reason = 'tool_calls' if tool_calls else 'stop'
    elif reason == 'MAX_TOKENS':
        reason = 'length'
    return {
        'choices': [{'index': 0, 'message': message, 'finish_reason': reason}],
        'usage': {
            'prompt_tokens': int(usage.get('promptTokenCount') or 0),
            'completion_tokens': int(usage.get('candidatesTokenCount') or 0) + int(usage.get('thoughtsTokenCount') or 0),
            'prompt_tokens_details': {'cached_tokens': int(usage.get('cachedContentTokenCount') or 0)},
            'completion_tokens_details': {'reasoning_tokens': int(usage.get('thoughtsTokenCount') or 0)},
            'total_tokens': int(usage.get('totalTokenCount') or 0),
        },
    }


class GeminiProtocol(ChatProtocol):
    chat_path = '/models/{model}:generateContent'
    parallel_option = False
    native_fields = ('_gemini_parts',)
    encode = staticmethod(_openai_to_gemini)

    def decode(self, data: dict) -> dict:
        return _gemini_to_openai(data)

    def finish_reason(self, data: dict) -> str:
        candidate = (data.get('candidates') or [{}])[0] or {}
        return candidate.get('finishReason') or ''

    def authorize(self, api_key: str) -> dict:
        return {'x-goog-api-key': api_key} if api_key else {}

    def stream_url(self, endpoint: str) -> str:
        return endpoint.replace(':generateContent', ':streamGenerateContent') + '?alt=sse'

    def count_request(self, payload: dict) -> CountRequest:
        target = 'models/' + quote(payload['model'], safe='')
        body = {'generateContentRequest': {'model': target, **self.encode(payload)}}
        return CountRequest('/' + target + ':countTokens', body, 'totalTokens')

    def models(self, payload: dict) -> tuple[list, list[str]]:
        rows = payload.get('models', [])
        return rows, sorted({
            str(item.get('name')).removeprefix('models/').strip()
            for item in rows if isinstance(item, dict) and item.get('name')
            and 'generateContent' in item.get('supportedGenerationMethods', ['generateContent'])
        })

    def event(self, data: dict, calls: ToolCallStream | None, received_text: bool) -> StreamPart:
        if calls is not None:
            calls.gemini((data.get('candidates') or [{}])[0])
        part = self.decode(data)
        return StreamPart(part['choices'][0]['message']['content'], part['usage'] if data.get('usageMetadata') else {})
