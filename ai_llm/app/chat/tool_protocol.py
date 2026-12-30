"""旧接口的文本工具调用兼容层。"""
from __future__ import annotations

import json
import re
import uuid
from html import unescape
from xml.etree import ElementTree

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
    for _start, _end, name, arguments in matches[:8]:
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
