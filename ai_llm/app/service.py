"""提供兼容 OpenAI 的统一模型服务。"""
from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import inspect
import re
import time
import uuid
import zipfile
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from html import unescape
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote
from xml.etree import ElementTree

import aiohttp

from .tools import PluginToolRegistry
from .tool_context import ToolContext, context_overflow
from .balance import BalanceReader
from .audit import InvocationAudit
from .runtime import AgentRuntime
from .public_tools import PublicToolStore
from .inference import DEFAULT_EFFORT, DEFAULT_TIER, apply_inference, normalize_inference, repair_parameters

ToolHandler = Callable[[str, dict], Awaitable[dict] | dict]
CompletionValidator = Callable[[str, list[dict]], str | None]


class AIToolTimeoutError(RuntimeError):
    """Tool timeout must not trigger provider failover and repeat side effects."""


_HIDDEN_REASONING_TAGS = {'analysis', 'reasoning', 'think', 'thinking'}
_XML_TAG_PATTERN = re.compile(r'<\s*(/?)\s*([a-z][\w:-]*)\b[^>]*>', re.IGNORECASE)
_MARKUP_TAG = re.compile(
    r'</?[A-Za-z_\u3400-\u9fff][^<>]*>',
    re.DOTALL,
)
_TAGGED_SCALAR = re.compile(
    r'<[A-Za-z_\u3400-\u9fff][^<>]*>\s*'
    r'(?P<value>[^<>]*?)\s*'
    r'</[A-Za-z_\u3400-\u9fff][^<>]*>',
    re.IGNORECASE | re.DOTALL,
)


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


def _strip_tool_protocol(content: str, *, enabled: bool = True) -> str:
    """Remove residual angle-bracket protocol from a tool-enabled reply."""
    text = str(content or '')
    if not enabled:
        return text.strip()
    tags = list(_MARKUP_TAG.finditer(text))
    if not tags:
        return text.strip()
    first, last = tags[0], tags[-1]
    if len(tags) == 1 and not first.group(0).rstrip().endswith('/>'):
        return text[:first.start()].strip()
    return (text[:first.start()] + text[last.end():]).strip()


class AIServiceError(RuntimeError):
    pass


class AIProviderError(AIServiceError):
    """表示可触发故障切换的接口错误。"""

    pass


class AIExecutionIncomplete(AIServiceError):
    """表示 Agent 未完成必要操作。"""

    execution_incomplete = True


def _xml_scalar(value: str):
    text = str(value or '').strip()
    if not text:
        return ''
    if text.lower() == 'true':
        return True
    if text.lower() == 'false':
        return False
    if text.lower() == 'null':
        return None
    if text[:1] in ('{', '[', '"') or re.fullmatch(r'-?(?:\d+\.?\d*|\.\d+)', text):
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            pass
    return text


def _xml_element_value(element: ElementTree.Element) -> object:
    children = list(element)
    if not children:
        return _xml_scalar(element.text or '')
    result: dict[str, object] = {}
    for child in children:
        value = _xml_element_value(child)
        if child.tag in result:
            previous = result[child.tag]
            if isinstance(previous, list):
                previous.append(value)
            else:
                result[child.tag] = [previous, value]
        else:
            result[child.tag] = value
    return result


def _xml_tool_arguments(element: ElementTree.Element) -> dict:
    """Read both nested XML arguments and common attribute/JSON variants."""
    arguments = {key: _xml_scalar(value) for key, value in element.attrib.items()}
    value = _xml_element_value(element)
    if isinstance(value, dict):
        arguments.update(value)
    return arguments


def _protocol_name_key(value: str) -> str:
    """Normalize harmless model spelling drift such as generateimage."""
    return re.sub(r'[^a-z0-9]+', '', str(value or '').casefold())


def _canonical_protocol_name(value: str, names: dict[str, str]) -> str:
    exact = names.get(str(value or '').casefold())
    if exact:
        return exact
    key = _protocol_name_key(value)
    matches = {name for folded, name in names.items() if _protocol_name_key(folded) == key}
    return matches.pop() if len(matches) == 1 else ''


def _canonical_argument_name(value: str, properties: set[str]) -> str:
    folded = str(value or '').casefold()
    exact = [name for name in properties if name.casefold() == folded]
    if exact:
        return exact[0]
    key = _protocol_name_key(value)
    matches = [name for name in properties if _protocol_name_key(name) == key]
    return matches[0] if len(matches) == 1 else ''


def _generic_protocol_call(
    content: str, definitions: dict[str, dict], canonical_names: dict[str, str],
) -> tuple[int, int, str, dict] | None:
    """Parse wrapper-style markup using only registered tool schemas."""
    scalars = list(_TAGGED_SCALAR.finditer(content))
    tool_marker = next((
        (match, name)
        for match in scalars
        if (name := _canonical_protocol_name(
            unescape(match.group('value')).strip(), canonical_names,
        ))
    ), None)
    if tool_marker is None:
        return None

    marker, name = tool_marker
    properties = definitions[name]['properties']
    arguments = {}
    for key in properties:
        attribute = re.search(
            rf'<[^>]*\bname\s*=\s*(["\']){re.escape(key)}\1[^>]*>'
            rf'(.*?)</[^>]+>',
            content, re.IGNORECASE | re.DOTALL,
        )
        direct = re.search(
            rf'<\s*{re.escape(key)}\b[^>]*>(.*?)</\s*{re.escape(key)}\s*>',
            content, re.IGNORECASE | re.DOTALL,
        )
        match = attribute or direct
        if match:
            arguments[key] = _xml_scalar(
                unescape(match.group(2 if attribute else 1)).strip()
            )

    recognized = [
        (match, key)
        for match in scalars if match.start() >= marker.end()
        if (key := _canonical_argument_name(
            unescape(match.group('value')).strip(), properties,
        ))
    ]
    ignored = {unescape(match.group('value')).strip() for match in scalars}
    for index, (match, key) in enumerate(recognized):
        if key in arguments:
            continue
        end = recognized[index + 1][0].start() if index + 1 < len(recognized) else len(content)
        raw = unescape(_MARKUP_TAG.sub('', content[match.end():end]))
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        while lines and lines[0] in ignored:
            lines.pop(0)
        if lines:
            arguments[key] = _xml_scalar('\n'.join(lines))

    tags = list(_MARKUP_TAG.finditer(content))
    return tags[0].start(), tags[-1].end(), name, arguments


def _xml_tool_calls(content: str, tools: list[dict] | None) -> tuple[list[dict], str]:
    """将兼容接口返回的受限 XML 转为工具调用。"""
    if not content or not tools or '<' not in content:
        return [], content
    definitions = {}
    for item in tools:
        function = item.get('function', {}) if isinstance(item, dict) else {}
        name = str(function.get('name') or '')
        if name:
            parameters = function.get('parameters') or {}
            properties = parameters.get('properties') or {}
            definitions[name] = {
                'required': set(parameters.get('required') or []),
                'properties': set(properties) | set(parameters.get('required') or []),
            }
    if not definitions:
        return [], content

    canonical_names = {name.casefold(): name for name in definitions}
    name_pattern = '|'.join(re.escape(name) for name in definitions)
    protocol_pattern = re.compile(
        rf'<(?P<block>{name_pattern})\b[^>]*>(?P<body>.*?)'
        rf'</\s*(?P=block)\s*>|<(?P<self>{name_pattern})\b[^>]*/>',
        re.IGNORECASE | re.DOTALL,
    )
    matches: list[tuple[int, int, str, dict]] = []
    for match in protocol_pattern.finditer(content):
        name = canonical_names[(match.group('block') or match.group('self')).casefold()]
        try:
            arguments = _xml_tool_arguments(ElementTree.fromstring(match.group(0)))
        except ElementTree.ParseError:
            body_value = _xml_scalar(match.group('body') or '')
            arguments = body_value if isinstance(body_value, dict) else {}
        matches.append((match.start(), match.end(), name, arguments))

    occupied = [(start, end) for start, end, _name, _arguments in matches]
    generic = _generic_protocol_call(content, definitions, canonical_names)
    if generic and not any(
        left < generic[1] and generic[0] < right for left, right in occupied
    ):
        matches.append(generic)
        occupied.append((generic[0], generic[1]))

    def is_occupied(position: int) -> bool:
        return any(start <= position < end for start, end in occupied)

    for name, definition in definitions.items():
        if definition['required']:
            continue
        opening_pattern = re.compile(rf'<{re.escape(name)}\s*>', re.IGNORECASE)
        for match in opening_pattern.finditer(content):
            if not is_occupied(match.start()):
                matches.append((match.start(), match.end(), name, {}))

    matches.sort(key=lambda item: item[0])
    calls = []
    cleaned = content
    for start, end, name, arguments in matches[:8]:
        calls.append({
            'id': f'xml_{uuid.uuid4().hex}',
            'type': 'function',
            'function': {
                'name': name,
                'arguments': json.dumps(arguments, ensure_ascii=False),
            },
        })
    for start, end, _name, _arguments in sorted(matches[:8], reverse=True):
        cleaned = cleaned[:start] + cleaned[end:]
    return calls, cleaned.strip()


def _text_tool_protocol(tools: list[dict] | None) -> str:
    """生成不支持函数调用时的 XML 工具协议。"""
    definitions = []
    example = ''
    for item in tools or []:
        function = item.get('function', {}) if isinstance(item, dict) else {}
        name = str(function.get('name') or '').strip()
        if not name:
            continue
        parameters = function.get('parameters') or {}
        properties = parameters.get('properties') or {}
        required = set(parameters.get('required') or [])
        arguments = ', '.join(
            f"{key}{'*' if key in required else ''}" for key in properties
        ) or '无参数'
        definitions.append(f'{name}({arguments})')
        if not example:
            if properties:
                key = next(iter(properties))
                example = (
                    f'例如调用 {name} 时输出 '
                    f'<{name}><{key}>实际参数值</{key}></{name}>。'
                )
            else:
                example = f'例如调用 {name} 时输出 <{name}/>。'
    if not definitions:
        return ''
    return (
        '工具文本兼容协议：优先使用接口原生 tool_calls。若当前模型不能输出原生工具调用，'
        '则在需要调用工具时只输出 XML，不要同时输出解释文字。根元素名必须逐字等于'
        '下列工具名，参数元素名必须逐字等于下列参数名，不要发明包装或占位标签。'
        + example
        + '对象或数组参数写成 JSON 文本，XML 特殊字符必须转义。一次最多调用 8 个工具。'
        + '只能使用以下工具，星号表示必填参数：' + '；'.join(definitions)
    )


def _tools_parameter_unsupported(error_text: str) -> bool:
    text = str(error_text or '').casefold()
    tool_marker = any(marker in text for marker in (
        'tools', 'function_call', 'function calling', '函数调用',
    ))
    unsupported = any(marker in text for marker in (
        'unsupported', 'not support', 'unknown', 'unrecognized', 'invalid',
        'extra_forbidden', '不支持', '未知参数', '无效参数',
    ))
    return tool_marker and unsupported


PROVIDER_TYPES = {
    'openai', 'openai_compatible', 'openai_responses', 'gemini', 'gemini_openai', 'grok',
    'agnes', 'novelai', 'jimeng2api', 'z_image_gitee',
}
_PROVIDER_PATH_DEFAULTS = {
    'chat_path': '/chat/completions',
    'models_path': '/models',
    'image_path': '/images/generations',
    'image_edit_path': '/images/edits',
}


def provider_paths(api_type: str) -> dict[str, str]:
    paths = dict(_PROVIDER_PATH_DEFAULTS)
    if api_type == 'openai_responses':
        paths['chat_path'] = '/responses'
    elif api_type == 'gemini':
        paths['chat_path'] = '/models/{model}:generateContent'
    elif api_type == 'novelai':
        paths['image_path'] = '/ai/generate-image'
    return paths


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
    if api_key:
        if provider.get('api_type') == 'gemini':
            headers['x-goog-api-key'] = api_key
        else:
            headers['Authorization'] = f'Bearer {api_key}'
    return headers


def _message_text(content) -> str:
    if isinstance(content, list):
        return ''.join(
            str(item.get('text') or '') for item in content
            if isinstance(item, dict) and item.get('type') in {'text', 'input_text', 'output_text'}
        )
    return str(content or '')


def _adapt_chat_payload(provider: dict, payload: dict) -> dict:
    result = copy.deepcopy(payload)
    model = str(result.get('model') or '').lower().split('/')[-1]
    if provider.get('api_type') == 'openai' or model.startswith(('o1', 'o3', 'o4', 'gpt-5', 'gpt-6')):
        if 'max_tokens' in result:
            result['max_completion_tokens'] = result.pop('max_tokens')
    if model.startswith(('o1', 'o3', 'o4', 'gpt-5', 'gpt-6')):
        result.pop('temperature', None)
    if model.startswith(('glm-', 'kimi-k2.')) and result.get('tool_choice') == 'required':
        result['tool_choice'] = 'auto'
    return result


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
    if calls and any(item.get('type') == 'reasoning' for item in data['output']):
        message['_response_output'] = data['output']
    return {'choices': [{'message': message,
                         'finish_reason': 'length' if data.get('status') == 'incomplete' else 'stop'}],
            'usage': {**usage, 'prompt_tokens': usage.get('input_tokens', 0), 'completion_tokens': usage.get('output_tokens', 0)}}


def _openai_to_gemini(payload: dict) -> dict:
    contents, system_parts, call_names = [], [], {}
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
            contents.append({'role': 'user', 'parts': [{'functionResponse': {'name': name, 'response': response}}]})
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
            tool_calls.append({
                'id': f'gemini_{uuid.uuid4().hex}', 'type': 'function',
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
    return {
        'choices': [{'index': 0, 'message': message, 'finish_reason': 'tool_calls' if tool_calls else 'stop'}],
        'usage': {
            'prompt_tokens': int(usage.get('promptTokenCount') or 0),
            'completion_tokens': int(usage.get('candidatesTokenCount') or 0),
            'total_tokens': int(usage.get('totalTokenCount') or 0),
        },
    }


class _ConfigDefaults(TypedDict):
    enabled: bool
    active_provider: str
    auto_switch: bool
    auto_fetch_models: bool
    request_timeout: int
    reasoning_effort: str
    service_tier: str
    temperature: float
    max_tokens: int
    max_tool_rounds: int
    runtime_prompt: str
    audit_include_content: bool
    context: dict[str, float]
    skills: dict[str, bool | list[str]]
    mcp: dict[str, bool | list[dict]]
    providers: list[dict]


DEFAULT_CONFIG: _ConfigDefaults = {
    'enabled': True,
    'active_provider': 'ytea',
    'auto_switch': True,
    'auto_fetch_models': True,
    'request_timeout': 120,
    'reasoning_effort': DEFAULT_EFFORT,
    'service_tier': DEFAULT_TIER,
    'temperature': 0.7,
    'max_tokens': 8192,
    'max_tool_rounds': 6,
    'runtime_prompt': '',
    'audit_include_content': False,
    'context': {
        'max_tokens': 65536,
        'max_turns': 30,
        'compress_enabled': True,
        'keep_recent_ratio': 0.25,
    },
    'skills': {'enabled': True, 'enabled_ids': []},
    'mcp': {'enabled': False, 'servers': []},
    'providers': [
        {
            'id': 'ytea',
            'name': 'YTea',
            'api_type': 'openai_compatible',
            'base_url': 'https://api.ytea.top/v1',
            'api_key': '',
            'model': '',
            'models': [],
            'model_priority': [],
            'disabled_models': [],
            'model_priority_enabled': True,
            'priority': 100,
            'enabled': True,
            'builtin': True,
        }
    ],
}


def normalize_config(value: dict | None) -> dict:
    incoming = value if isinstance(value, dict) else {}
    result = {key: copy.deepcopy(incoming.get(key, default)) for key, default in DEFAULT_CONFIG.items()}
    result.update(normalize_inference(result.get('reasoning_effort'), result.get('service_tier')))
    providers = result.get('providers')
    if not isinstance(providers, list) or not providers:
        providers = copy.deepcopy(DEFAULT_CONFIG['providers'])
    seen = set()
    normalized = []
    for raw in providers:
        if not isinstance(raw, dict):
            continue
        item = copy.deepcopy(raw)
        item['id'] = str(item.get('id') or uuid.uuid4().hex[:8]).strip()
        if not item['id'] or item['id'] in seen:
            continue
        seen.add(item['id'])
        item['name'] = str(item.get('name') or item['id']).strip()
        api_type = str(item.get('api_type') or 'openai_compatible').strip().lower()
        item['api_type'] = api_type if api_type in PROVIDER_TYPES else 'openai_compatible'
        item['base_url'] = str(item.get('base_url') or '').strip().rstrip('/')
        item['api_key'] = str(item.get('api_key') or '').strip()
        item['model'] = str(item.get('model') or '').strip()
        item.update(normalize_inference(item.get('reasoning_effort'), item.get('service_tier'), inherit=True))
        item['enabled'] = bool(item.get('enabled', True))
        item['builtin'] = bool(item.get('builtin', False))
        item['priority'] = min(10000, max(0, int(item.get('priority', 100))))
        item['model_priority_enabled'] = bool(item.get('model_priority_enabled', True))
        for key, default in _PROVIDER_PATH_DEFAULTS.items():
            path = str(item.get(key) or '').strip()[:256]
            # Old versions persisted generic defaults; blank now means type-aware automatic routing.
            if path == default and not item.get('custom_paths'):
                path = ''
            if path and (not path.startswith('/') or path.startswith('//') or '?' in path or '#' in path):
                raise ValueError('自定义请求路径必须以单个 / 开头，不包含查询参数或域名')
            item[key] = path
        item['balance_enabled'] = bool(item.get('balance_enabled', True))
        item['custom_paths'] = True
        models = item.get('models', [])
        if not isinstance(models, list):
            models = []
        models = list(dict.fromkeys(str(model).strip() for model in models if str(model).strip()))[:1000]
        if item['model'] and item['model'] not in models:
            models.insert(0, item['model'])
        if not item['model'] and models:
            item['model'] = models[0]
        priority = item.get('model_priority', [])
        if not isinstance(priority, list):
            priority = []
        priority = list(dict.fromkeys(str(model).strip() for model in priority if str(model).strip()))
        priority.extend(model for model in models if model not in priority)
        disabled = item.get('disabled_models', [])
        if not isinstance(disabled, list):
            disabled = []
        item['disabled_models'] = [str(model) for model in disabled if str(model) in models]
        item['models'] = models
        item['model_priority'] = priority[:1000]
        saved_health = item.get('health', {})
        if isinstance(saved_health, dict):
            item['health'] = {
                str(model): {
                    'ok': bool(value.get('ok', False)),
                    'error': str(value.get('error') or '')[:160],
                    'checked_at': int(value.get('checked_at', 0) or 0),
                    'latency_ms': int(value.get('latency_ms', 0) or 0),
                    'reply': str(value.get('reply') or '')[:200],
                }
                for model, value in saved_health.items()
                if isinstance(value, dict) and str(model) in models
            }
        else:
            item['health'] = {}
        if item['base_url']:
            normalized.append(item)
    if not normalized:
        normalized = copy.deepcopy(DEFAULT_CONFIG['providers'])
    result['providers'] = normalized
    enabled = [item for item in normalized if item['enabled']]
    if result.get('active_provider') not in {item['id'] for item in enabled}:
        result['active_provider'] = (enabled or normalized)[0]['id']
    result['enabled'] = bool(result.get('enabled', True))
    result['auto_switch'] = bool(result.get('auto_switch', True))
    result['auto_fetch_models'] = bool(result.get('auto_fetch_models', True))
    result['request_timeout'] = min(600, max(5, int(result.get('request_timeout', 120))))
    result['temperature'] = min(2.0, max(0.0, float(result.get('temperature', 0.7))))
    result['max_tokens'] = min(131072, max(1, int(result.get('max_tokens', 8192))))
    result['max_tool_rounds'] = min(20, max(1, int(result.get('max_tool_rounds', 6))))
    result['runtime_prompt'] = str(result.get('runtime_prompt') or '')[:30000]
    result['audit_include_content'] = bool(result.get('audit_include_content', False))
    context = result.get('context')
    if not isinstance(context, dict):
        context = {}
    result['context'] = {
        'max_tokens': min(2_000_000, max(0, int(context.get('max_tokens', 65536)))),
        'max_turns': min(1000, max(0, int(context.get('max_turns', 30)))),
        'compress_enabled': bool(context.get('compress_enabled', True)),
        'keep_recent_ratio': min(0.8, max(0.1, float(context.get('keep_recent_ratio', 0.25)))),
    }
    skills = result.get('skills')
    if not isinstance(skills, dict):
        skills = {}
    enabled_ids = skills.get('enabled_ids', [])
    result['skills'] = {
        'enabled': bool(skills.get('enabled', True)),
        'enabled_ids': list(dict.fromkeys(
            str(item).strip() for item in enabled_ids if str(item).strip()
        ))[:200] if isinstance(enabled_ids, list) else [],
    }
    mcp = result.get('mcp')
    if not isinstance(mcp, dict):
        mcp = {}
    servers = []
    for raw in mcp.get('servers', []) if isinstance(mcp.get('servers'), list) else []:
        if not isinstance(raw, dict):
            continue
        server = {
            'id': str(raw.get('id') or uuid.uuid4().hex[:8]).strip()[:64],
            'name': str(raw.get('name') or raw.get('id') or 'MCP').strip()[:100],
            'endpoint': str(raw.get('endpoint') or '').strip()[:1000],
            'headers': {
                str(key)[:64]: str(val)[:2000]
                for key, val in (raw.get('headers') or {}).items()
            } if isinstance(raw.get('headers'), dict) else {},
            'timeout': min(60, max(5, int(raw.get('timeout', 20)))),
            'enabled': bool(raw.get('enabled', True)),
        }
        if server['id']:
            servers.append(server)
    result['mcp'] = {'enabled': bool(mcp.get('enabled', False)), 'servers': servers[:50]}
    return result


class AIService:
    supports_model_timeout = True
    supports_stream_timeout = True
    supports_continuous_tools = True

    def __init__(self, config: dict, save_callback, data_dir: str = ''):
        self._config = normalize_config(config)
        self._save_callback = save_callback
        self._lock = asyncio.Lock()
        self._chat_session: aiohttp.ClientSession | None = None
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._health: dict[tuple[str, str], dict] = {}
        for provider in self._config.get('providers', []):
            for model, health in (provider.get('health') or {}).items():
                if isinstance(health, dict):
                    self._health[(provider['id'], model)] = copy.deepcopy(health)
        self.tool_registry = PluginToolRegistry()
        self._balance_reader = BalanceReader()
        self.runtime = AgentRuntime(self, data_dir or '.')
        self.public_tools = PublicToolStore(self.runtime.data_dir)
        self._archive_retired_settings(config)
        self.audit = InvocationAudit(data_dir or '.')
        self.audit.set_include_content(self._config.get('audit_include_content', False))

    def _archive_retired_settings(self, config: dict) -> None:
        """Preserve removed business settings before the next normalized save."""
        retired = {key: copy.deepcopy(config[key]) for key in ('persona', 'cron_jobs') if key in config}
        if not retired:
            return
        path = Path(self.runtime.data_dir) / 'retired_features.json'
        try:
            with path.open('x', encoding='utf-8') as file:
                json.dump(retired, file, ensure_ascii=False, indent=2)
        except FileExistsError:
            pass

    async def close(self) -> None:
        if self._chat_session is not None:
            await self._chat_session.close()
        await self.runtime.stop()
        await self.public_tools.close()
        self.tool_registry.clear()

    def _chat_http(self) -> aiohttp.ClientSession:
        """复用连接，认证只随当前请求发送，禁止跨请求保存 Cookie。"""
        if self._chat_session is None or self._chat_session.closed:
            self._chat_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        return self._chat_session

    def register_plugin_tools(
        self, plugin_name: str, tools: list[dict], handler: ToolHandler | None = None,
    ) -> list[str]:
        """以 ai_llm 原生格式为本插件注册私有工具（跨请求生效）。

        tools 为 OpenAI Chat Completions 格式定义；handler 签名为
        ``handler(name, arguments)``。工具只对本插件发起的请求可见。
        """
        return self.tool_registry.register(plugin_name, tools, handler)

    def unregister_plugin_tools(self, plugin_name: str) -> None:
        """注销插件注册的全部工具（供插件停止时调用）。"""
        self.tool_registry.unregister(str(plugin_name or '').strip())

    def plugin_tool_snapshot(self) -> dict[str, list[str]]:
        """返回 {插件名: [工具名]} 快照（管理面板用）。"""
        return self.tool_registry.snapshot()

    async def provider_balances(self) -> dict:
        providers = copy.deepcopy(self._config['providers'])
        results = await asyncio.gather(*(self._balance_reader.read(item) for item in providers))
        return {item['id']: result for item, result in zip(providers, results)}

    def model_tool_catalog(self, *, consumer_plugin: str = '') -> list[dict]:
        """Only centrally installed public tools; never publish plugin registrations."""
        return self.public_tools.catalog()

    def model_tool_definitions(self, selected=None, *, consumer_plugin: str = '', context: dict | None = None) -> list[dict]:
        context = context or {}
        provider = self._provider(str(context.get('provider_id') or '')) or {}
        return self.public_tools.definitions(selected, provider_id=provider.get('id', ''),
                                             model=str(context.get('model') or provider.get('model') or ''))

    async def call_model_tool(self, name: str, arguments: dict, *, consumer_plugin: str = '', context: dict | None = None):
        context = context or {}
        provider = self._provider(str(context.get('provider_id') or '')) or {}
        return await self.public_tools.call(name, arguments, provider_id=provider.get('id', ''),
                                            model=str(context.get('model') or provider.get('model') or ''))

    async def create_public_tool(
        self, requirement: str, *, consumer_plugin: str = '', provider_id: str = '', model: str = '',
        tool_id: str = '', provider_ids: list[str] | None = None, models: list[str] | None = None,
    ) -> dict:
        """Let a plugin ask AI to author and persist a new public Agent tool.

        Returns the saved tool with id/function_name/origin. Generation never runs
        code, publishes private registrations, enables tools or overwrites an ID.
        Omitted tool_id allows automatic suffixes when the generated ID is taken.
        """
        if not isinstance(requirement, str) or not requirement.strip():
            raise ValueError('请描述需要创建的工具')
        if not isinstance(consumer_plugin, str) or len(consumer_plugin.strip()) > 128:
            raise ValueError('consumer_plugin 应为不超过 128 字符的插件名')
        consumer_plugin = consumer_plugin.strip()
        for label, value in (('provider_ids', provider_ids), ('models', models)):
            if value is not None and (not isinstance(value, list) or any(not isinstance(item, str) for item in value)):
                raise ValueError(f'{label} 必须是字符串数组')
        if tool_id:
            tool_id = await asyncio.to_thread(self.public_tools.require_available_id, tool_id)
        result = await self.complete(
            [{'role': 'user', 'content': str(requirement)[:12000]}], provider_id=provider_id, model=model,
            system_prompt=(
                '你是 AI LLM 服务的 Python 工具作者。根据需求输出一个 JSON 对象，不要 Markdown。'
                '字段：id（字母开头，仅字母数字下划线，最长48字符），name，description，'
                'parameters（OpenAI object JSON Schema），code（完整 Python 源码字符串），'
                'config（默认配置对象），timeout（1到120秒）。'
                '源码必须定义 run(arguments, config)，允许 async def。只使用 Python 标准库。'
                '函数返回可 JSON 序列化的结果，不读取机器人平台、环境变量或模型接口密钥。'
                '不要捏造 API Key；需要的外部凭据通过 config 参数配置。'
                '保持用途明确，不创建后台进程、自动安装依赖或无限循环。'
            ), max_tokens=6000, temperature=0.2, prepare_context=False,
            enable_public_tools=False, include_plugin_tools=False, enable_runtime_tools=False,
            consumer_plugin=consumer_plugin or 'ai_llm_tool_author',
        )
        raw = str(result.get('text') or '').strip()
        if raw.startswith('```'):
            raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw)
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError('AI 未返回有效工具 JSON，请重试或手动编辑') from error
        if not isinstance(item, dict):
            raise ValueError('AI 返回的工具必须是 JSON 对象')
        if tool_id:
            item['id'] = tool_id
        item['enabled'] = False
        item['provider_ids'] = provider_ids or []
        item['models'] = models or []
        item['origin'] = {
            'kind': 'ai', 'plugin': consumer_plugin,
            'provider_id': str(result.get('provider_id') or provider_id),
            'model': str(result.get('model') or model), 'created_at': int(time.time()),
        }
        saved = await asyncio.to_thread(self.public_tools.save_generated, item, fixed_id=bool(tool_id))
        return {**saved, 'key': saved['id'], 'function_name': 'tool_' + saved['id']}


    def config(self, *, public: bool = False, section: str = '') -> dict:
        sections = {
            'overview': (
                'enabled', 'auto_switch', 'auto_fetch_models', 'request_timeout',
                'temperature', 'max_tokens', 'max_tool_rounds', 'reasoning_effort', 'service_tier',
                'audit_include_content',
            ),
            'providers': ('active_provider', 'providers'),
            'context': ('runtime_prompt', 'context'),
            'skills': ('skills',),
            'mcp': ('mcp',),
            'test': ('active_provider', 'providers'),
            'logs': (),
        }
        section = str(section or '').strip().lower()
        fields = sections.get(section)
        result = (
            {key: copy.deepcopy(self._config.get(key)) for key in fields}
            if fields is not None else copy.deepcopy(self._config)
        )
        if section == 'overview':
            providers = self._config.get('providers', [])
            enabled = [item for item in providers if item.get('enabled')]
            result['metrics'] = {
                'providers': len(enabled),
                'models': sum(
                    len(set(item.get('models', [])) - set(item.get('disabled_models', [])))
                    for item in enabled
                ),
            }
        elif section == 'logs':
            result['providers'] = [
                {'id': item.get('id'), 'name': item.get('name')}
                for item in self._config.get('providers', [])
            ]
        if public and section != 'logs':
            for provider in result.get('providers') or []:
                provider['api_key_set'] = bool(provider.get('api_key'))
                provider['api_key'] = '********' if provider['api_key_set'] else ''
                saved_health = provider.get('health', {})
                for model in provider['models']:
                    health = saved_health.get(model) or self._health.get((provider['id'], model), {})
                    if health:
                        provider.setdefault('health', {})[model] = health
            for server in (result.get('mcp') or {}).get('servers', []):
                headers = server.get('headers', {})
                server['headers_set'] = bool(headers)
                server['headers'] = {key: '********' for key in headers}
            if fields is None:
                result['runtime_status'] = self.runtime.status()
                result['public_tools'] = self.public_tools.catalog()
            elif section == 'overview':
                result['runtime_status'] = self.runtime.status(details=False)
        return result

    async def save(self, incoming: dict, *, section: str = '') -> dict:
        async with self._lock:
            value = copy.deepcopy(incoming) if isinstance(incoming, dict) else {}
            self._archive_retired_settings(value)
            old = {item['id']: item for item in self._config['providers']}
            for provider in value.get('providers', []):
                previous = old.get(str(provider.get('id') or ''))
                if previous and provider.get('api_key') in ('', '********') and provider.get('api_key_set'):
                    provider['api_key'] = previous.get('api_key', '')
                provider.pop('api_key_set', None)
            old_servers = {
                item.get('id'): item for item in self._config.get('mcp', {}).get('servers', [])
            }
            for server in (value.get('mcp') or {}).get('servers', []) if isinstance(value.get('mcp'), dict) else []:
                previous = old_servers.get(server.get('id'), {})
                if server.get('headers_set') and all(val == '********' for val in (server.get('headers') or {}).values()):
                    server['headers'] = previous.get('headers', {})
                server.pop('headers_set', None)
            merged = copy.deepcopy(self._config)
            merged.update(value)
            self._config = normalize_config(merged)
            self._cooldowns.clear()
            self.audit.set_include_content(self._config.get('audit_include_content', False))
            self._save_callback(self._config)
            return self.config(public=True, section=section)

    def _provider(self, provider_id: str = '') -> dict | None:
        target = provider_id or self._config['active_provider']
        return next((item for item in self._config['providers'] if item['id'] == target and item['enabled']), None)

    def available(self) -> bool:
        """检查服务是否至少有一个可用模型。"""
        return bool(self._config.get('enabled') and self._candidates())

    def _candidates(self, provider_id: str = '', model: str = '') -> list[tuple[dict, str]]:
        primary = self._provider(provider_id)
        if primary is None:
            return []
        providers = [primary]
        if self._config['auto_switch'] and not provider_id:
            providers.extend(sorted(
                [item for item in self._config['providers'] if item['enabled'] and item['id'] != primary['id']],
                key=lambda item: (-item['priority'], item['id']),
            ))
        result: list[tuple[dict, str]] = []
        for provider in providers:
            if model:
                disabled = set(provider.get('disabled_models', []))
                catalog = {
                    *(provider.get('models') or []),
                    *(provider.get('model_priority') or []),
                    provider.get('model'),
                }
                models = [model] if model in catalog and model not in disabled else []
            elif provider['model_priority_enabled'] and self._config['auto_switch']:
                models = [
                    item for item in provider['model_priority']
                    if item not in provider.get('disabled_models', [])
                ]
            else:
                models = (
                    [provider['model']]
                    if provider['model'] not in provider.get('disabled_models', [])
                    else []
                )
            result.extend((provider, candidate) for candidate in models if candidate)
        return result

    def _chat_candidates(self, provider_id: str, model: str, remaining: float | None) -> list[tuple[dict, str]]:
        candidates = self._candidates(provider_id, model)
        if not self._config['auto_switch'] or model:
            return candidates[:1]
        if remaining is None:
            return candidates
        now = time.monotonic()
        self._cooldowns = {k: v for k, v in self._cooldowns.items() if v > now}
        # 保留管理员优先级，全部冷却时先尝试最早恢复的模型。
        return sorted(
            candidates, key=lambda pair: self._cooldowns.get((pair[0]['id'], pair[1]), 0),
        )[:2]

    async def fetch_models(self, provider_id: str) -> list[str]:
        provider = self._provider(provider_id)
        if provider is None:
            raise AIServiceError('接口不存在或未启用')
        headers = _provider_headers(provider)
        timeout = aiohttp.ClientTimeout(total=min(60, self._config['request_timeout']))
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(_provider_endpoint(provider, 'models_path'), headers=headers) as response,
        ):
            raw = await response.text()
            if response.status < 200 or response.status >= 300:
                raise AIServiceError(f'HTTP {response.status}: {raw[:200]}')
        try:
            payload = json.loads(raw)
            if provider.get('api_type') == 'gemini':
                rows = payload.get('models', [])
                models = sorted({
                    str(item.get('name')).removeprefix('models/').strip()
                    for item in rows if isinstance(item, dict) and item.get('name')
                    and 'generateContent' in item.get('supportedGenerationMethods', ['generateContent'])
                })
            else:
                rows = payload.get('data', [])
                models = sorted({
                    str(item.get('id')).strip() for item in rows
                    if isinstance(item, dict) and item.get('id')
                })
        except (AttributeError, json.JSONDecodeError) as error:
            raise AIServiceError('接口未返回有效的模型列表') from error
        if not models:
            raise AIServiceError('接口未返回模型')
        async with self._lock:
            target = self._provider(provider_id)
            if target:
                target['models'] = models
                target['model_priority'] = [m for m in target['model_priority'] if m in models]
                target['model_priority'].extend(m for m in models if m not in target['model_priority'])
                target['disabled_models'] = [m for m in target.get('disabled_models', []) if m in models]
                target['health'] = {
                    model: health for model, health in (target.get('health') or {}).items()
                    if model in models
                }
                if target['model'] not in models:
                    target['model'] = models[0]
                self._save_callback(self._config)
        return models

    async def moderate(
        self, text: str, *, provider_id: str = '', model: str = 'omni-moderation-latest',
    ) -> dict:
        """调用接口的内容审核服务。"""
        provider = self._provider(provider_id)
        if provider is None:
            raise AIServiceError('没有可用的内容审核接口')
        value = str(text or '').strip()
        if not value:
            return {'flagged': False, 'categories': [], 'model': model}
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if provider.get('api_key'):
            headers['Authorization'] = f"Bearer {provider['api_key']}"
        timeout = aiohttp.ClientTimeout(total=min(30, self._config['request_timeout']))
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.post(
                    provider['base_url'] + '/moderations', headers=headers,
                    json={'model': model, 'input': value},
                ) as response,
            ):
                raw = await response.text()
                if response.status < 200 or response.status >= 300:
                    raise AIServiceError(f'内容审核接口 HTTP {response.status}: {raw[:200]}')
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as error:
            raise AIServiceError(f'内容审核接口不可用：{error}') from error
        try:
            payload = json.loads(raw)
            item = (payload.get('results') or [])[0]
            categories = item.get('categories') or {}
        except (AttributeError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise AIServiceError('内容审核接口返回格式无效') from error
        return {
            'flagged': bool(item.get('flagged')),
            'categories': [str(name) for name, hit in categories.items() if hit],
            'model': str(payload.get('model') or model),
        }

    async def generate_image(
        self, prompt: str, *, candidates: list[dict], size: str = '1024x1024',
        reference_image: bytes | None = None,
    ) -> dict:
        """按指定路由生成图片并自动切换故障接口。"""
        value = str(prompt or '').strip()
        if not value:
            raise AIServiceError('生图描述不能为空')
        route = []
        seen = set()
        for item in candidates or []:
            if not isinstance(item, dict) or not item.get('enabled', True):
                continue
            provider_id = str(item.get('provider_id') or '').strip()
            model = str(item.get('model') or '').strip()
            key = (provider_id, model)
            if not provider_id or not model or key in seen:
                continue
            provider = self._provider(provider_id)
            if provider is not None:
                route.append((provider, model))
                seen.add(key)
        if not route:
            raise AIServiceError('没有配置可用的生图接口与模型')
        image_size = size if size in {'256x256', '512x512', '1024x1024', '1024x1536', '1536x1024'} else '1024x1024'
        errors = []
        timeout = aiohttp.ClientTimeout(total=min(180, max(30, self._config['request_timeout'])))
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for provider, model in route:
                headers = _provider_headers(provider)
                try:
                    if provider.get('api_type') == 'novelai' and reference_image:
                        raise AIProviderError('NovelAI 预设暂不支持参考图编辑')
                    if reference_image:
                        form = aiohttp.FormData()
                        form.add_field('model', model)
                        form.add_field('prompt', value)
                        form.add_field('size', image_size)
                        form.add_field('n', '1')
                        form.add_field(
                            'image', reference_image, filename='reference.png',
                            content_type='image/png',
                        )
                        request = session.post(
                            _provider_endpoint(provider, 'image_edit_path'), headers=headers, data=form,
                        )
                    else:
                        image_payload: dict[str, object]
                        if provider.get('api_type') == 'novelai':
                            width, height = (int(item) for item in image_size.split('x', 1))
                            image_payload = {
                                'input': value,
                                'model': model,
                                'action': 'generate',
                                'parameters': {
                                    'width': width, 'height': height, 'n_samples': 1,
                                    'steps': 28, 'scale': 5, 'sampler': 'k_euler_ancestral',
                                },
                            }
                        else:
                            image_payload = {
                                'model': model, 'prompt': value, 'size': image_size, 'n': 1,
                            }
                        request = session.post(
                            _provider_endpoint(provider, 'image_path'),
                            headers={**headers, 'Content-Type': 'application/json'},
                            json=image_payload,
                        )
                    async with request as response:
                        if response.status < 200 or response.status >= 300:
                            raw = await response.text()
                            raise AIProviderError(f'HTTP {response.status}: {raw[:200]}')
                        content_type = response.headers.get('Content-Type', '').lower()
                        if provider.get('api_type') == 'novelai' or 'application/zip' in content_type:
                            binary = await response.read()
                            try:
                                with zipfile.ZipFile(io.BytesIO(binary)) as archive:
                                    image_name = next(
                                        name for name in archive.namelist()
                                        if name.lower().endswith(('.png', '.jpg', '.jpeg', '.webp'))
                                    )
                                    encoded = base64.b64encode(
                                        archive.read(image_name)
                                    ).decode('ascii')
                            except (zipfile.BadZipFile, StopIteration, OSError) as error:
                                raise AIProviderError('NovelAI 接口未返回有效的图片 ZIP') from error
                            return {
                                'url': '', 'b64_json': encoded, 'provider_id': provider['id'],
                                'provider': provider.get('name') or provider['id'], 'model': model,
                            }
                        raw = await response.text()
                    payload = json.loads(raw)
                    item = (payload.get('data') or [])[0]
                    url = str(item.get('url') or '').strip()
                    encoded = str(item.get('b64_json') or '').strip()
                    if not url and not encoded:
                        raise AIProviderError('接口未返回 url 或 b64_json')
                    return {
                        'url': url, 'b64_json': encoded, 'provider_id': provider['id'],
                        'provider': provider.get('name') or provider['id'], 'model': model,
                    }
                except (
                    aiohttp.ClientError, asyncio.TimeoutError, TimeoutError,
                    AttributeError, IndexError, TypeError, json.JSONDecodeError, AIProviderError,
                ) as error:
                    errors.append(f"{provider.get('name') or provider['id']}/{model}: {error}")
        raise AIServiceError('所有生图接口均失败：' + '；'.join(errors)[:1000])

    async def probe_models(
        self, provider_id: str, models: list[str] | None = None, *, apply_results: bool = False,
    ) -> list[dict]:
        provider = self._provider(provider_id)
        if provider is None:
            raise AIServiceError('接口不存在或未启用')
        candidates = list(dict.fromkeys(
            str(model).strip() for model in (models or provider.get('models', []))
            if str(model).strip()
        ))[:100]
        if not candidates:
            raise AIServiceError('该接口没有可测活模型')
        semaphore = asyncio.Semaphore(4)

        async def probe(model: str) -> dict:
            started = time.perf_counter()
            try:
                async with semaphore:
                    result = await self._request(provider, {
                        'model': model, 'messages': [{'role': 'user', 'content': '只回复 OK。'}],
                        'max_tokens': 64,
                    })
                    choices = result.get('choices') or []
                    if not choices or not isinstance(choices[0].get('message'), dict):
                        raise AIProviderError('测活响应缺少 message')
                    message = choices[0]['message']
                    reply = _strip_hidden_reasoning(_message_text(message.get('content')))
                    limited = choices[0].get('finish_reason') == 'length'
                    if not (reply or message.get('tool_calls') or limited):
                        raise AIProviderError('接口成功响应但无有效输出，请检查模型类型与内容限制')
                return {
                    'model': model, 'ok': True,
                    'latency_ms': round((time.perf_counter() - started) * 1000),
                    'reply': reply[:100], 'error': '',
                    'warning': '输出预算已耗尽，接口连通但尚未生成正文' if limited and not reply else '',
                    'usage': result.get('usage') or {},
                }
            except (AIServiceError, aiohttp.ClientError, TimeoutError) as error:
                health = {
                    'ok': False, 'error': str(error)[:160], 'checked_at': int(time.time()),
                }
                return {
                    'model': model, 'ok': False,
                    'latency_ms': round((time.perf_counter() - started) * 1000),
                    'reply': '', 'error': health['error'],
                }

        results = await asyncio.gather(*(probe(model) for model in candidates))
        async with self._lock:
            target = next((item for item in self._config['providers'] if item['id'] == provider_id), None)
            if target:
                if apply_results:
                    successful = [item['model'] for item in results if item['ok']]
                    old_priority = list(target.get('model_priority') or target.get('models') or [])
                    target['model_priority'] = successful + [
                        model for model in old_priority
                        if model not in successful and model in target.get('models', [])
                    ]
                    target['disabled_models'] = [
                        model for model in target.get('disabled_models', []) if model not in successful
                    ]
                health = target.setdefault('health', {})
                for result in results:
                    record = {
                        'ok': bool(result['ok']),
                        'error': str(result.get('error') or '')[:160],
                        'checked_at': int(time.time()),
                        'latency_ms': int(result.get('latency_ms') or 0),
                        'reply': str(result.get('reply') or '')[:200],
                        'warning': str(result.get('warning') or '')[:200],
                    }
                    health[result['model']] = record
                    self._health[(provider_id, result['model'])] = copy.deepcopy(record)
                self._save_callback(self._config)
        return results

    async def _request(self, provider: dict, payload: dict, run_id: str = '') -> dict:
        adapted = _adapt_chat_payload(provider, payload)
        while True:
            try:
                return await self._request_once(provider, adapted, run_id)
            except AIProviderError as error:
                detail = str(error)
                if context_overflow(error) or not detail.startswith(('HTTP 400:', 'HTTP 422:')):
                    raise
                previous_keys = adapted.keys() & payload.keys()
                if not repair_parameters(adapted, detail):
                    raise
                # 后续工具轮次沿用本次兼容处理，不修改调用方消息或其他候选的设置。
                for key in previous_keys - adapted.keys():
                    if key != 'max_tokens':
                        payload.pop(key, None)

    async def _request_once(self, provider: dict, payload: dict, run_id: str = '') -> dict:
        headers = _provider_headers(provider, content_type='application/json')
        request_payload = (
            _openai_to_gemini(payload)
            if provider.get('api_type') == 'gemini' else payload
        )
        if provider.get('api_type') == 'openai_responses':
            request_payload = _responses_payload(payload)
        endpoint = _provider_endpoint(
            provider, 'chat_path', model=str(payload.get('model') or ''),
        )
        timeout = aiohttp.ClientTimeout(total=self._config['request_timeout'])
        body = json.dumps(request_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        attempt_id = self.audit.attempt_start(
            run_id, provider, str(payload.get('model') or ''), payload, request_bytes=len(body),
        ) if run_id else ''
        started = time.perf_counter()
        try:
            async with self._chat_http().post(
                endpoint, headers=headers, data=body, timeout=timeout,
            ) as response:
                first_byte_ms = round((time.perf_counter() - started) * 1000)
                raw = await response.text()
                if response.status < 200 or response.status >= 300:
                    if run_id:
                        self.audit.attempt_finish(
                            run_id, attempt_id, status='error', http_status=response.status,
                            response=raw, error=f'HTTP {response.status}', ttfb_ms=first_byte_ms,
                            response_headers=dict(response.headers),
                        )
                    raise AIProviderError(f'HTTP {response.status}: {raw[:300]}')
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as error:
            if run_id:
                self.audit.attempt_finish(
                    run_id, attempt_id, status='error', http_status=None, error=str(error) or type(error).__name__,
                )
            raise
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise AIProviderError('接口返回的 JSON 必须是对象')
            if data.get('error'):
                raise AIProviderError(str(data['error'])[:300])
            if provider.get('api_type') == 'gemini':
                data = _gemini_to_openai(data)
            elif provider.get('api_type') == 'openai_responses':
                data = _responses_to_chat(data)
        except (json.JSONDecodeError, AIProviderError) as error:
            if run_id:
                self.audit.attempt_finish(
                    run_id, attempt_id, status='error', http_status=response.status,
                    response=raw, error=str(error) if isinstance(error, AIProviderError) else 'invalid JSON', ttfb_ms=first_byte_ms,
                    response_headers=dict(response.headers),
                )
            if isinstance(error, AIProviderError):
                raise
            raise AIProviderError('接口返回了无效 JSON') from error
        if run_id:
            self.audit.attempt_finish(
                run_id, attempt_id, status='success', http_status=response.status,
                response=data, usage=data.get('usage') or {}, ttfb_ms=first_byte_ms,
                response_headers=dict(response.headers),
            )
        return data

    async def _stream_candidate(
        self, provider: dict, model: str, messages: list[dict],
        system_prompt: str, temperature: float | None, max_tokens: int | None, run_id: str = '',
        *, inference: dict[str, str],
    ) -> AsyncGenerator[dict, None]:
        payload_messages = copy.deepcopy(messages)
        if system_prompt:
            payload_messages.insert(0, {'role': 'system', 'content': system_prompt})
        payload = {
            'model': model,
            'messages': payload_messages,
            'temperature': self._config['temperature'] if temperature is None else temperature,
            'max_tokens': self._config['max_tokens'] if max_tokens is None else max_tokens,
            'stream': True,
        }
        apply_inference(payload, provider, self._config, inference)
        if provider.get('api_type') in {'gemini', 'openai_responses'}:
            payload.pop('stream', None)
            data = await self._request(provider, payload, run_id)
            message = (data.get('choices') or [{}])[0].get('message') or {}
            content = _strip_hidden_reasoning(_message_text(message.get('content')))
            if not content:
                raise AIProviderError('接口返回了空消息，请增加输出预算或检查内容限制')
            yield {
                'type': 'meta', 'provider_id': provider['id'],
                'provider_name': provider['name'], 'model': model,
            }
            yield {'type': 'delta', 'text': content}
            yield {'type': 'done', 'usage': data.get('usage') or {}}
            return
        payload = _adapt_chat_payload(provider, payload)
        headers = _provider_headers(provider, content_type='application/json')
        headers['Accept'] = 'text/event-stream'
        timeout = aiohttp.ClientTimeout(total=self._config['request_timeout'])

        while True:
            body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            attempt_id = self.audit.attempt_start(
                run_id, provider, model, payload, request_bytes=len(body),
            ) if run_id else ''
            request_started = time.perf_counter()
            async with self._chat_http().post(
                _provider_endpoint(provider, 'chat_path', model=model),
                headers=headers, data=body, timeout=timeout,
            ) as response:
                if response.status < 200 or response.status >= 300:
                    raw = await response.text()
                    elapsed = round((time.perf_counter() - request_started) * 1000)
                    if run_id:
                        self.audit.attempt_finish(
                            run_id, attempt_id, status='error', http_status=response.status,
                            response=raw, error=f'HTTP {response.status}', ttfb_ms=elapsed,
                            response_headers=dict(response.headers),
                        )
                    error = AIProviderError(f'HTTP {response.status}: {raw[:300]}')
                    if response.status in {400, 422} and not context_overflow(error) and repair_parameters(payload, raw):
                        continue
                    raise error

                yield {'type': 'meta', 'provider_id': provider['id'],
                       'provider_name': provider['name'], 'model': model}
                content_type = response.headers.get('Content-Type', '').lower()
                if 'event-stream' not in content_type and 'ndjson' not in content_type:
                    raw = await response.text()
                    elapsed = round((time.perf_counter() - request_started) * 1000)
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError as error:
                        raise AIProviderError('stream response was not valid JSON') from error
                    content = (data.get('choices') or [{}])[0].get('message', {}).get('content', '')
                    if isinstance(content, list):
                        content = ''.join(
                            str(part.get('text') or '') for part in content
                            if isinstance(part, dict)
                        )
                    content = _strip_hidden_reasoning(str(content or ''))
                    if not content:
                        raise AIProviderError('stream response contained no text')
                    yield {'type': 'delta', 'text': content}
                    if run_id:
                        self.audit.attempt_finish(
                            run_id, attempt_id, status='success', http_status=response.status,
                            response=data, usage=data.get('usage') or {}, ttfb_ms=elapsed,
                            response_headers=dict(response.headers),
                        )
                    yield {'type': 'done', 'usage': data.get('usage') or {}}
                    return

                usage: dict = {}
                saw_delta = False
                response_text = []
                first_token_ms = None
                output_filter = _HiddenReasoningFilter()
                async for raw_line in response.content:
                    line = raw_line.decode('utf-8', errors='replace').strip()
                    if not line or line.startswith(':'):
                        continue
                    if line.startswith('data:'):
                        line = line[5:].strip()
                    if line == '[DONE]':
                        break
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get('error'):
                        raise AIProviderError(str(event['error']))
                    usage = event.get('usage') or usage
                    choices = event.get('choices') or []
                    if not choices:
                        continue
                    delta = (choices[0] or {}).get('delta') or {}
                    content = delta.get('content', '')
                    if isinstance(content, list):
                        content = ''.join(
                            str(part.get('text') or '') for part in content
                            if isinstance(part, dict)
                        )
                    if content:
                        content = output_filter.feed(str(content))
                    if content:
                        if first_token_ms is None:
                            first_token_ms = round((time.perf_counter() - request_started) * 1000)
                        saw_delta = True
                        response_text.append(content)
                        yield {'type': 'delta', 'text': content}
                tail = output_filter.finish()
                if tail:
                    if first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - request_started) * 1000)
                    saw_delta = True
                    response_text.append(tail)
                    yield {'type': 'delta', 'text': tail}
                if not saw_delta:
                    raise AIProviderError('stream response contained no text')
                self._health[(provider['id'], model)] = {
                    'ok': True, 'error': '', 'checked_at': int(time.time()),
                }
                if run_id:
                    self.audit.attempt_finish(
                        run_id, attempt_id, status='success', http_status=response.status,
                        response={'text': ''.join(response_text)}, usage=usage,
                        ttfb_ms=first_token_ms, response_headers=dict(response.headers),
                    )
                yield {'type': 'done', 'usage': usage}
                return

        raise AIProviderError('stream request failed')

    async def stream_complete(
        self,
        messages: list[dict],
        *,
        system_prompt: str = '',
        provider_id: str = '',
        model: str = '',
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        session_id: str = '',
        runtime_prompt: str = '',
        prepare_context: bool = True,
        consumer_plugin: str = '',
        model_timeout: float | None = None,
    ) -> AsyncGenerator[dict, None]:
        if not self._config['enabled']:
            raise AIServiceError('AI module is disabled')
        inference = normalize_inference(reasoning_effort, service_tier, inherit=True)
        remaining = max(0.0, float(model_timeout or 0)) or None
        run_id = self.runtime.begin_run(session_id)
        error_text = ''
        started_output = False
        final_text = []
        final_usage: dict = {}
        self.audit.start(run_id, kind='stream', session_id=session_id, consumer_plugin=consumer_plugin, request={
            'messages': messages, 'system_prompt': system_prompt, 'runtime_prompt': runtime_prompt,
            'provider_id': provider_id, 'model': model, 'temperature': temperature,
            'max_tokens': max_tokens, 'model_timeout': remaining,
        })
        try:
            candidates = self._chat_candidates(provider_id, model, remaining)
            if not candidates:
                raise AIServiceError('no available AI provider')
            prepared_messages = (
                self.runtime.prepare_context(messages)
                if prepare_context and self._config.get('context', {}).get('compress_enabled', True)
                else copy.deepcopy(messages)
            )
            prompts = [
                self._config.get('runtime_prompt', ''),
                system_prompt, runtime_prompt,
            ]
            combined_prompt = '\n\n'.join(item.strip() for item in prompts if str(item).strip())
            last_error = None
            for index, (provider, candidate_model) in enumerate(candidates):
                key = (provider['id'], candidate_model)
                can_switch = index + 1 < len(candidates)
                first_wait = min(12.0, remaining * 0.45) if remaining and can_switch else None
                try:
                    async with aclosing(self._stream_candidate(
                        provider, candidate_model, prepared_messages, combined_prompt,
                        temperature, max_tokens,
                        run_id, inference=inference,
                    )) as source:
                        while True:
                            # 只计等待上游的时间，yield 后的 QQ 投递不占用模型预算。
                            wait = first_wait if first_wait is not None and not started_output else remaining
                            if wait is not None and wait <= 0:
                                raise TimeoutError('模型等待时间已用完')
                            start = time.monotonic()
                            try:
                                async with asyncio.timeout(wait):
                                    event = await anext(source, None)
                            except TimeoutError as exc:
                                raise TimeoutError('流式模型响应超时') from exc
                            finally:
                                elapsed = time.monotonic() - start
                                if remaining is not None:
                                    remaining -= elapsed
                                if first_wait is not None:
                                    first_wait -= elapsed
                            if event is None:
                                break
                            event['run_id'] = run_id
                            if event.get('type') == 'delta' and event.get('text'):
                                started_output = True
                                final_text.append(str(event['text']))
                            elif event.get('type') == 'done':
                                final_usage = event.get('usage') or {}
                            yield event
                    self._cooldowns.pop(key, None)
                    return
                except (AIProviderError, aiohttp.ClientError, TimeoutError) as error:
                    last_error = error
                    self.audit.fail_running_attempt(run_id, str(error))
                    self._health[key] = {
                        'ok': False, 'error': str(error)[:160], 'checked_at': int(time.time()),
                    }
                    if remaining is not None and not model and (
                        isinstance(error, (TimeoutError, aiohttp.ClientConnectionError))
                        or str(error).startswith(('HTTP 429:', 'HTTP 5'))
                    ):
                        self._cooldowns[key] = time.monotonic() + 60
                    if started_output or not can_switch or (remaining is not None and remaining <= 0):
                        raise
                    self.audit.event(run_id, 'failover', {
                        'provider_id': provider['id'], 'model': candidate_model, 'error': str(error),
                        'next_model': candidates[index + 1][1],
                    })
            raise last_error or AIServiceError('all AI providers failed')
        except (asyncio.CancelledError, GeneratorExit):
            error_text = 'interrupted'
            self.audit.fail_running_attempt(run_id, error_text)
            raise
        except Exception as error:
            error_text = str(error)
            raise
        finally:
            self.audit.finish(
                run_id, response={'text': ''.join(final_text)}, usage=final_usage, error=error_text,
            )
            self.runtime.finish_run(run_id, error_text)

    async def complete(
        self,
        messages: list[dict],
        *,
        system_prompt: str = '',
        provider_id: str = '',
        model: str = '',
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        tools: list[dict] | None = None,
        tool_handler: ToolHandler | None = None,
        max_tool_rounds: int | None = None,
        continuous_tools: bool = False,
        on_context_compact: Callable[[dict], None] | None = None,
        session_id: str = '',
        runtime_prompt: str = '',
        enable_runtime_tools: bool = False,
        enable_public_tools: bool = False,
        consumer_plugin: str = '',
        runtime_capabilities: list[str] | None = None,
        required_tools: list[str] | None = None,
        prepare_context: bool = True,
        completion_validator: CompletionValidator | None = None,
        execute_tools: bool = True,
        include_plugin_tools: bool = True,
        tool_timeout: float = 120,
        model_timeout: float | None = None,
    ) -> dict:
        if not self._config['enabled']:
            raise AIServiceError('AI LLM 服务未启用')
        inference = normalize_inference(reasoning_effort, service_tier, inherit=True)
        # 交互请求共享模型等待时间，工具执行仍由单独的 tool_timeout 限制。
        remaining = max(0.0, float(model_timeout or 0)) or None
        run_id = self.runtime.begin_run(session_id)
        error_text = ''
        final_result = None
        self.audit.start(run_id, kind='complete', session_id=session_id, consumer_plugin=consumer_plugin, request={
            'messages': messages, 'system_prompt': system_prompt, 'runtime_prompt': runtime_prompt,
            'provider_id': provider_id, 'model': model, 'temperature': temperature,
            'max_tokens': max_tokens, 'tools': tools or [],
            'enable_runtime_tools': enable_runtime_tools, 'runtime_capabilities': runtime_capabilities or [],
            'enable_public_tools': bool(enable_public_tools),
            'required_tools': required_tools or [],
            'prepare_context': bool(prepare_context),
            'model_timeout': remaining,
        })
        try:
            candidates = self._chat_candidates(provider_id, model, remaining)
            if not candidates:
                raise AIServiceError('没有可用的 AI 接口')
            prepared_messages = (
                self.runtime.prepare_context(messages)
                if not continuous_tools and prepare_context and self._config.get('context', {}).get('compress_enabled', True)
                else copy.deepcopy(messages)
            )
            prompts = [
                self._config.get('runtime_prompt', ''),
                system_prompt, runtime_prompt,
            ]
            combined_prompt = '\n\n'.join(item.strip() for item in prompts if str(item).strip())
            runtime_tools = await self.runtime.tools(
                capability_types=runtime_capabilities,
            ) if enable_runtime_tools else []
            # 本插件自己注册的工具（严格隔离：不含任何其它插件的工具）。
            plugin_tools = (
                self.tool_registry.definitions(consumer_plugin)
                if consumer_plugin and include_plugin_tools else []
            )
            caller_tools = list(tools or [])
            caller_tool_names = {
                str(item.get('function', {}).get('name') or '')
                for item in caller_tools if isinstance(item, dict)
            }
            caller_tool_names.discard('')
            plugin_tool_names = {
                str(item.get('function', {}).get('name') or '')
                for item in plugin_tools if isinstance(item, dict)
            }
            all_tools = list(caller_tools)
            known = {item.get('function', {}).get('name') for item in all_tools}
            for item in [*plugin_tools, *runtime_tools]:
                name = item['function']['name']
                if name not in known:
                    all_tools.append(item)
                    known.add(name)

            base_tools = list(all_tools)
            active_provider, active_model = candidates[0]
            public_tool_names = set()

            def public_definitions(provider, candidate_model):
                definitions = self.public_tools.definitions(provider_id=provider['id'], model=candidate_model) if enable_public_tools else []
                existing = {item['function']['name'] for item in base_tools}
                definitions = [item for item in definitions if item['function']['name'] not in existing]
                return [*base_tools, *definitions], {item['function']['name'] for item in definitions}

            all_tools, public_tool_names = public_definitions(active_provider, active_model)

            runtime_tool_names = {item['function']['name'] for item in runtime_tools}

            async def dispatch_tool(name: str, arguments: dict):
                if name in caller_tool_names:
                    if tool_handler is None:
                        return {'ok': False, 'error': '调用级工具缺少 handler'}
                    value = tool_handler(name, arguments)
                    return await value if inspect.isawaitable(value) else value
                if consumer_plugin and name in plugin_tool_names:
                    value = await self.tool_registry.call(consumer_plugin, name, arguments)
                    return {'ok': True} if value is None else value
                if name in runtime_tool_names:
                    return await self.runtime.call_tool(name, arguments)
                if name in public_tool_names:
                    return await self.public_tools.call(name, arguments, provider_id=active_provider['id'], model=active_model)
                return {'ok': False, 'error': '工具未在本次请求中启用'}

            tool_started = False

            async def combined_handler(name: str, arguments: dict):
                nonlocal tool_started
                tool_started = True
                tool_id = self.audit.tool_start(run_id, name, arguments)
                try:
                    try:
                        async with asyncio.timeout(max(0.01, float(tool_timeout))):
                            result = await dispatch_tool(name, arguments)
                    except TimeoutError as error:
                        raise AIToolTimeoutError(f'工具 {name} 执行超时') from error
                    self.audit.tool_finish(run_id, tool_id, result=result)
                    return result
                except Exception as error:
                    self.audit.tool_finish(run_id, tool_id, error=str(error))
                    raise
                except asyncio.CancelledError:
                    self.audit.tool_finish(run_id, tool_id, error='interrupted')
                    raise

            required = list(dict.fromkeys(
                str(name or '').strip() for name in (required_tools or [])
                if str(name or '').strip()
            ))
            available = {
                str(item.get('function', {}).get('name') or '')
                for item in all_tools if isinstance(item, dict)
            }
            missing = [name for name in required if name not in available]
            if missing:
                raise AIServiceError('必要工具不可用：' + '、'.join(missing))
            schemas = {
                str(item.get('function', {}).get('name') or ''): item.get('function', {})
                for item in all_tools if isinstance(item, dict)
            }
            needs_arguments = [
                name for name in required
                if (schemas.get(name, {}).get('parameters') or {}).get('required')
            ]
            if needs_arguments:
                raise AIServiceError(
                    '必要工具不能无参数预执行：' + '、'.join(needs_arguments)
                )
            if required:
                if not execute_tools:
                    raise AIServiceError('单轮生成不能预执行必要工具')
                evidence_messages: list[dict[str, object]] = []
                for index, name in enumerate(required):
                    call_id = f'required_{run_id}_{index}'
                    result = await combined_handler(name, {})
                    if isinstance(result, dict) and (
                        result.get('ok') is False
                        or ('error' in result and len(result) == 1)
                    ):
                        detail = result.get('error') or '未知错误'
                        raise AIServiceError(f'必要工具 {name} 执行失败：{detail}')
                    evidence_messages.extend((
                        {
                            'role': 'assistant',
                            'content': '',
                            'tool_calls': [{
                                'id': call_id,
                                'type': 'function',
                                'function': {'name': name, 'arguments': '{}'},
                            }],
                        },
                        {
                            'role': 'tool',
                            'tool_call_id': call_id,
                            'name': name,
                            'content': json.dumps(
                                result, ensure_ascii=False, default=str,
                            )[:12000],
                        },
                    ))
                if prepared_messages:
                    prepared_messages = [
                        *prepared_messages[:-1], *evidence_messages, prepared_messages[-1],
                    ]
                else:
                    prepared_messages = evidence_messages

            async def request(payload: dict) -> dict:
                nonlocal remaining
                if remaining is None:
                    return await self._request(active_provider, payload, run_id)
                if remaining <= 0:
                    raise TimeoutError('模型等待时间已用完')
                # 首次请求有备选时给后者留出时间。执行过工具后不再切换。
                timeout = remaining
                if can_switch and not tool_started:
                    timeout = min(12.0, remaining * 0.45)
                started = time.monotonic()
                try:
                    async with asyncio.timeout(timeout):
                        return await self._request(active_provider, payload, run_id)
                except TimeoutError as exc:
                    raise TimeoutError(f'模型响应超时（已等待 {time.monotonic() - started:.1f} 秒）') from exc
                finally:
                    remaining -= time.monotonic() - started

            last_error = None
            for index, (provider, candidate_model) in enumerate(candidates):
                can_switch = index + 1 < len(candidates)
                key = (provider['id'], candidate_model)
                try:
                    active_provider, active_model = provider, candidate_model
                    all_tools, public_tool_names = public_definitions(provider, candidate_model)
                    result = await self._complete_candidate(
                        provider, candidate_model, prepared_messages, combined_prompt,
                        temperature, max_tokens, all_tools or None,
                        combined_handler if all_tools else None, max_tool_rounds,
                        run_id, completion_validator,
                        execute_tools=execute_tools, request=request, inference=inference,
                        continuous_tools=continuous_tools, on_context_compact=on_context_compact,
                    )
                    self._cooldowns.pop(key, None)
                    result['run_id'] = run_id
                    final_result = result
                    return result
                except (AIProviderError, aiohttp.ClientError, TimeoutError) as error:
                    last_error = error
                    detail = str(error) or type(error).__name__
                    self.audit.fail_running_attempt(run_id, detail)
                    self._health[key] = {
                        'ok': False, 'error': detail[:160], 'checked_at': int(time.time()),
                    }
                    if remaining is not None and not model and not tool_started and (
                        isinstance(error, (TimeoutError, aiohttp.ClientConnectionError))
                        or detail.startswith(('HTTP 429:', 'HTTP 5'))
                    ):
                        self._cooldowns[key] = time.monotonic() + 60
                    if tool_started or not can_switch or (remaining is not None and remaining <= 0):
                        raise
                    self.audit.event(run_id, 'failover', {
                        'provider_id': provider['id'], 'model': candidate_model, 'error': detail,
                        'next_model': candidates[index + 1][1],
                    })
            raise last_error or AIServiceError('所有接口均不可用')
        except asyncio.CancelledError:
            error_text = 'interrupted'
            self.audit.fail_running_attempt(run_id, error_text)
            raise
        except Exception as error:
            error_text = str(error) or type(error).__name__
            raise
        finally:
            self.audit.finish(
                run_id, response=final_result,
                usage=(final_result or {}).get('usage') or {}, error=error_text,
            )
            self.runtime.finish_run(run_id, error_text)

    async def run_agent(self, messages: list[dict], **kwargs) -> dict:
        """启用中央运行能力并执行 Agent。"""
        kwargs['enable_runtime_tools'] = True
        kwargs.setdefault('enable_public_tools', True)
        return await self.complete(messages, **kwargs)


    async def _complete_candidate(
        self, provider, model, messages, system_prompt, temperature,
        max_tokens, tools, tool_handler, max_tool_rounds, run_id='',
        completion_validator: CompletionValidator | None = None,
        execute_tools: bool = True,
        *, request: Callable[[dict], Awaitable[dict]],
        inference: dict[str, str],
        continuous_tools: bool = False,
        on_context_compact: Callable[[dict], None] | None = None,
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
        if tools:
            payload['tools'] = tools
            payload['tool_choice'] = 'required' if completion_validator is not None else 'auto'
        apply_inference(payload, provider, self._config, inference)
        rounds = self._config['max_tool_rounds'] if max_tool_rounds is None else max_tool_rounds
        context = ToolContext(payload_messages, self._config['context'], on_context_compact) if continuous_tools else None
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
                    error_text = str(error).lower()
                    if context and context_overflow(error):
                        if not context.compact(payload, forced=True):
                            raise AIExecutionIncomplete(
                                '已压缩历史，当前任务、附件和工具定义仍超过模型上下文，请缩小输入或更换模型。'
                            ) from error
                    elif payload.get('tool_choice') == 'required' and 'tool_choice' in error_text:
                        payload['tool_choice'] = 'auto'
                    elif 'tools' in payload and _tools_parameter_unsupported(error_text):
                        payload.pop('tools', None)
                        payload.pop('tool_choice', None)
                        protocol = _text_tool_protocol(tools)
                        if system_prompt:
                            payload_messages[0]['content'] += '\n\n' + protocol
                        else:
                            payload_messages.insert(0, {'role': 'system', 'content': protocol})
                    elif 'max_tokens' in error_text and 'max_tokens' in payload:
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
            # 只在同一模型的工具循环内保留续问所需的原始状态，不混入回复正文。
            reasoning_state = {
                key: message[key] for key in (
                    'reasoning_content', 'reasoning_details', 'encrypted_content', '_response_output', '_gemini_parts',
                ) if key in message
            }
            fallback_content = _strip_hidden_reasoning(
                _message_text(message.get('content'))
            )
            text_protocol = False
            if not tool_calls:
                tool_calls, fallback_content = _xml_tool_calls(fallback_content, tools)
                text_protocol = bool(tool_calls)
            if not tool_calls:
                text = _strip_tool_protocol(fallback_content, enabled=bool(tools))
                if not text:
                    reason = (data.get('choices') or [{}])[0].get('finish_reason')
                    if reason == 'length':
                        raise AIProviderError('输出预算已耗尽但未生成正文，请增加 max_tokens（预算包含推理 token）')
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
                    continue
                self._health[(provider['id'], model)] = {
                    'ok': True, 'error': '', 'checked_at': int(time.time()),
                }
                return {
                    'text': text,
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
            text_results = []
            for call in tool_calls:
                function = call.get('function') or {}
                function_name = str(function.get('name') or '')
                try:
                    arguments = json.loads(function.get('arguments') or '{}')
                except (json.JSONDecodeError, TypeError) as error:
                    arguments = {}
                    detail = error.msg if isinstance(error, json.JSONDecodeError) else str(error)
                    result = {'ok': False, 'error': f'工具参数不是合法 JSON：{detail}'}
                else:
                    if not isinstance(arguments, dict):
                        result = {'ok': False, 'error': '工具参数必须是 JSON 对象'}
                    else:
                        result = tool_handler(function_name, arguments)
                        if asyncio.iscoroutine(result):
                            result = await result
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
