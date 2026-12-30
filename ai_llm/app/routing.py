"""根据实际请求能力和管理员的任务偏好选择候选。未知能力仍可尝试。"""
from __future__ import annotations

import base64
import struct
import time
import zlib

TASKS = ('chat', 'vision', 'review', 'auxiliary')
FEATURES = ('stream', 'tools', 'tool_stream', 'vision', 'structured', 'reasoning')
PROBE_SCHEMA = {
    'type': 'object', 'properties': {'ok': {'type': 'boolean'}},
    'required': ['ok'], 'additionalProperties': False,
}


def probe_payload(model: str, feature: str) -> dict:
    """能力检测独立于用户会话，不带系统指令、历史、插件和工具执行器。"""
    payload: dict = {'model': model, 'max_tokens': 128}
    content: str | list = '仅回复 OK'
    if feature in ('tools', 'tool_stream'):
        content = '请只调用一次 report_probe 函数，无需参数。'
        payload['tools'] = [{'type': 'function', 'function': {
            'name': 'report_probe', 'description': '确认收到测试请求',
            'parameters': {'type': 'object', 'properties': {}},
        }}]
        payload['tool_choice'] = 'auto'
    elif feature == 'structured':
        content = '测试成功。请按照规定的 JSON 结构确认，成功标记为真。'
    elif feature == 'reasoning':
        content = '计算 37 × 43 + 56，只回复最后的数字。'
        payload['max_tokens'] = 256
    elif feature == 'vision':
        content = [
            {'type': 'text', 'text': 'What color is the image? Answer in one English word.'},
            {'type': 'image_url', 'image_url': {'url': probe_image()}},
        ]
    payload['messages'] = [{'role': 'user', 'content': content}]
    return payload


def probe_called(message: dict) -> bool:
    return any(
        (call.get('function') or {}).get('name') == 'report_probe'
        for call in message.get('tool_calls') or [] if isinstance(call, dict)
    )


def task_routes(value: dict) -> dict:
    routes = {}
    for task in TASKS:
        route = value.get(task) if isinstance(value, dict) else None
        if isinstance(route, dict) and str(route.get('provider_id') or '').strip():
            routes[task] = {
                'provider_id': str(route['provider_id']).strip(),
                'model': str(route.get('model') or '').strip(),
            }
    return routes


def capabilities(value: dict, models: list[str]) -> dict:
    if not isinstance(value, dict):
        return {}
    return {
        model: {
            **{key: flags[key] for key in FEATURES if isinstance(flags.get(key), bool)},
            'checked_at': int(flags.get('checked_at') or 0),
        }
        for model, flags in value.items() if model in models and isinstance(flags, dict)
    }


def observe(provider: dict, model: str, **observations) -> bool:
    flags = provider.setdefault('capabilities', {}).setdefault(model, {})
    updated = {k: v for k, v in observations.items() if k in FEATURES and isinstance(v, bool)}
    if not updated or all(flags.get(k) is v for k, v in updated.items()):
        return False
    flags.update(updated, checked_at=int(time.time()))
    return True


def has_image(messages: list[dict]) -> bool:
    return any(
        isinstance(part, dict) and part.get('type') in ('image_url', 'input_image')
        for message in messages if isinstance(message.get('content'), list)
        for part in message['content']
    )


def has_reasoning(data: dict) -> bool:
    usage = data.get('usage') or {}
    choice = (data.get('choices') or [{}])[0] or {}
    message = choice.get('message') or choice.get('delta') or {}
    return bool(
        message.get('reasoning_content') or message.get('reasoning_details')
        or (data.get('item') or {}).get('type') == 'reasoning'
        or any(item.get('type') == 'reasoning' for item in data.get('output') or [])
        or any((usage.get(k) or {}).get('reasoning_tokens') for k in ('completion_tokens_details', 'output_tokens_details'))
        or usage.get('reasoning_tokens') or (data.get('usageMetadata') or {}).get('thoughtsTokenCount')
        or any(p.get('thought') for c in (data.get('candidates') or []) for p in (c.get('content') or {}).get('parts', []))
    )


def rank(candidates, route, cooldowns, *, vision=False, stream=False, tools=False, structured=False,
         reasoning=False, busy=()):
    """先避免已知不兼容和冷却中的候选；相同条件下保留管理员的顺序。"""
    needs = [k for k, enabled in (
        ('vision', vision), ('tools', tools), ('stream', stream),
        ('tool_stream', stream and tools), ('structured', structured), ('reasoning', reasoning),
    ) if enabled]
    now = time.monotonic()

    def score(pair):
        provider, model = pair
        flags = provider.get('capabilities', {}).get(model, {})
        until = cooldowns.get((provider['id'], model), 0)
        preferred = provider['id'] == route.get('provider_id') and (
            not route.get('model') or route['model'] == model
        )
        return (
            any(flags.get(k) is False for k in needs if k in ('vision', 'tools')),
            provider['id'] in busy,
            until if until > now else 0,
            sum(flags.get(k) is False for k in needs),
            not preferred,
            -sum(flags.get(k) is True for k in needs),
        )

    return sorted(candidates, key=score)


def unsupported(error: str, feature: str) -> bool:
    text = error.lower()
    if not text.startswith(('http 400:', 'http 422:')):
        return False
    keys = {
        'stream': ('streaming', 'stream', '流式'),
        'tools': ('tool', 'function calling', 'function_call', '函数调用'),
        'structured': ('response_format', 'text.format', 'json_schema', 'responsejsonschema',
                       'responsemimetype', 'response mime type', 'structured output'),
        'vision': ('image_url', 'input_image', 'vision', 'image input', '图片输入'),
        'reasoning': ('reasoning', 'thinking', '推理', '思考'),
    }
    return any(term in text for term in keys[feature]) and any(word in text for word in (
        'unsupported', 'not support', 'unknown', 'unrecognized', 'not allowed',
        'extra_forbidden', 'not permitted', 'not enabled', '不支持', '未知参数',
    ))


def probe_image() -> str:
    """只向模型发送本地生成的纯红色 PNG，不使用用户图片。"""
    def chunk(name, data):
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))

    header = struct.pack('>2I5B', 64, 64, 8, 2, 0, 0, 0)
    pixels = (b'\x00' + b'\xff\x00\x00' * 64) * 64
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')
    return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')
