"""记录并脱敏模型调用日志。"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import time
from collections import deque
from urllib.parse import urlsplit

_SENSITIVE_KEY = re.compile(
    r'(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|cookie|secret|password'
    r'|^token$|api[_-]?token|reasoning_content|reasoning_details|encrypted_content|thought_?signature|_response_output|_gemini_parts)',
    re.IGNORECASE,
)
_BEARER = re.compile(r'(?i)bearer\s+[a-z0-9._~+\-/=]+')
_INLINE_SECRET = re.compile(
    r'''(?i)(?P<label>\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password)'''
    r'''["']?\s*[:=]\s*["']?)[^\s,;&"'}\]]+'''
)
_PRIVATE_VALUE = re.compile(
    r'(?<![\w.])(?:127(?:\.\d{1,3}){3}|10(?:\.\d{1,3}){3}|'
    r'192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|'
    r'169\.254(?:\.\d{1,3}){2}|localhost)(?![\w.])',
    re.IGNORECASE,
)
_MAX_TEXT = 50000
_MAX_RECORDS = 500
_OMITTED = '[content omitted]'
_CONTENT_KEYS = {
    'content', 'messages', 'system_prompt', 'runtime_prompt', 'prompt', 'request',
    'response', 'arguments', 'result', 'body', 'code', 'text', 'structured', 'reply',
    'suggestions', 'input', 'output', 'payload', 'delta', 'choices', 'parts', 'tool_calls',
}
_EVENT_FIELDS = {'provider_id', 'model', 'next_provider', 'next_model', 'error', 'category'}
_HEADER_FIELDS = {'content-type', 'content-length', 'date', 'retry-after', 'request-id', 'x-request-id', 'authorization'}
_REQUEST_FIELDS = {
    'provider_id', 'model', 'stream', 'temperature', 'max_tokens', 'max_completion_tokens',
    'model_timeout', 'enable_runtime_tools', 'enable_public_tools', 'prepare_context',
    'reasoning_effort', 'service_tier', 'has_tools', 'tool_count', 'structured_output', 'task_type',
}
_INPUT = ('prompt_tokens', 'input_tokens', 'promptTokenCount')
_OUTPUT = ('completion_tokens', 'output_tokens', 'candidatesTokenCount')
_TOTAL = ('total_tokens', 'totalTokenCount')


def _redact_text(value: str) -> str:
    text = _BEARER.sub('Bearer ********', str(value))
    text = _INLINE_SECRET.sub(lambda match: match.group('label') + '********', text)
    return _PRIVATE_VALUE.sub('[private-address]', text)


def _request_metadata(value: dict) -> dict:
    result = {
        k: _redact_text(v) if isinstance(v, str) else v
        for k, v in value.items() if k in _REQUEST_FIELDS and (v is None or isinstance(v, (str, int, float)))
    }
    if 'tools' in value:
        tools = value['tools']
        result['has_tools'] = bool(tools)
        result['tool_count'] = len(tools) if isinstance(tools, list) else 0
    if 'response_format' in value or 'response_schema' in value:
        result['structured_output'] = bool(value.get('response_format') or value.get('response_schema'))
    return result


def _usage(value, depth: int = 0) -> dict:
    """保留计数、计费及明细。用量字段同样来自上游，不接受其附带的正文。"""
    if not isinstance(value, dict) or depth > 8:
        return {}
    result: dict = {}
    for key, item in value.items():
        if not isinstance(key, str) or _SENSITIVE_KEY.search(key) or key.lower() in _CONTENT_KEYS:
            continue
        if isinstance(item, dict):
            result[key] = _usage(item, depth + 1)
        elif isinstance(item, str) and item.isascii() and item.isdigit() and len(item) <= 20:
            result[key] = int(item)
        elif item is None or isinstance(item, int) or (isinstance(item, float) and math.isfinite(item)):
            result[key] = item
    return result


def _counts(usage: dict) -> tuple[int, int, int]:
    # Responses 适配后会同时携带 input_tokens 和 prompt_tokens，不可相加。
    def count(names):
        return next((int(usage[k]) for k in names if isinstance(usage.get(k), (int, float)) and usage[k] > 0), 0)

    prompt, completion = count(_INPUT), count(_OUTPUT)
    total = count(_TOTAL) or (prompt + completion + count(('thoughtsTokenCount',)))
    return prompt, completion, total


def _merge_counts(target: dict, source: dict) -> None:
    for key, value in source.items():
        if isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            _merge_counts(target[key], value)
        elif type(value) in (int, float):
            previous = target.get(key)
            target[key] = (previous if type(previous) in (int, float) else 0) + value
        else:
            target.setdefault(key, value)


def _aggregate(attempts: list[dict], fallback: dict | None) -> dict:
    # 每次 HTTP 请求只计一次。最终结果里的 usage 通常是末轮或已经合计的用量。
    usages = [item['usage'] for item in attempts if isinstance(item, dict) and item.get('usage')]
    if not usages:
        return _usage(fallback)
    if len(usages) == 1:
        return copy.deepcopy(usages[0])
    result: dict = {}
    prompt = completion = total = 0
    for usage in usages:
        _merge_counts(result, usage)
        p, c, t = _counts(usage)
        prompt += p
        completion += c
        total += t
    for names, count in ((_INPUT, prompt), (_OUTPUT, completion), (_TOTAL, total)):
        for key in names:
            if key in result or key == names[0]:
                result[key] = count
    return result


def _safe(value, depth: int = 0, *, include_content: bool = False, key: str = ''):
    if depth > 10:
        return '[depth limit]'
    name = key.casefold()
    if _SENSITIVE_KEY.search(key):
        return '********'
    if name in {'thinking', 'reasoning'} and not isinstance(value, dict):
        # OpenRouter 等服务在响应里使用同名字符串字段返回推理内容。
        return '********'
    if name == 'usage':
        return _usage(value)
    if name == 'endpoint':
        # 绝不存储 URL 中的用户名、密码和查询参数。
        try:
            uri = urlsplit(str(value or ''))
            host = _redact_text(uri.netloc.rsplit('@', 1)[-1]).replace('[private-address]', 'private-address')
            value = uri._replace(netloc=host, query='', fragment='').geturl()
        except ValueError:
            return _OMITTED
    if not include_content and value is not None:
        if name == 'request' and isinstance(value, dict):
            return _request_metadata(value)
        if name in _CONTENT_KEYS:
            return _OMITTED
        if name == 'error' and value:
            # HTTP 错误和工具异常可能原样包含请求、模型输出或用户消息。
            category = re.match(r'^(?:HTTP \d{3}|interrupted|cancelled|[a-zA-Z]+Error)\b', str(value))
            if category:
                return category[0]
            if '超时' in str(value) or 'timeout' in str(value).lower():
                return 'TimeoutError'
            return _OMITTED
        if name in {'data', 'request_headers', 'response_headers'}:
            allowed = _EVENT_FIELDS if name == 'data' else _HEADER_FIELDS
            if not isinstance(value, dict):
                return {}
            value = {
                k: v for k, v in value.items()
                if str(k).lower() in allowed and isinstance(v, (str, int, float))
            }
    if isinstance(value, dict):
        return {
            str(item_key): _safe(item, depth + 1, include_content=include_content, key=str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        # 仅截断正文中的超长数组，不能在重载时丢掉连续工具调用的计量。
        items = value if depth == 1 and name in {'attempts', 'tools'} else value[:500]
        return [_safe(item, depth + 1, include_content=include_content, key=key) for item in items]
    if isinstance(value, str):
        text = _redact_text(value)
        return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT] + '\n...[truncated]'
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return _safe(str(value), depth + 1, include_content=include_content, key=key)


class InvocationAudit:
    def __init__(self, data_dir: str, *, include_content: bool = False):
        self._path = os.path.join(data_dir, 'invocation_logs.json')
        self._records: deque[dict] = deque(maxlen=_MAX_RECORDS)
        self._encoded: dict[int, bytes] = {}
        self._include_content = bool(include_content)
        self._load()

    def set_include_content(self, enabled: bool) -> None:
        if self._include_content == bool(enabled):
            return
        self._include_content = bool(enabled)
        if not self._include_content:
            # 同步清除已有正文和序列化缓存，包括仍在进行的调用。
            self._records = deque((self._safe(item) for item in self._records), maxlen=_MAX_RECORDS)
            self._encoded.clear()
            self._save()

    def _safe(self, value, *, key: str = ''):
        return _safe(value, include_content=self._include_content, key=key)

    def _load(self):
        try:
            with open(self._path, encoding='utf-8') as file:
                values = json.load(file)
            if isinstance(values, list):
                for item in values[-_MAX_RECORDS:]:
                    if isinstance(item, dict):
                        record = self._safe(item)
                        record['usage'] = _aggregate(record.get('attempts') or [], record.get('usage'))
                        self._records.append(record)
                self._save()
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self, changed: dict | None = None):
        # 每次事件只序列化当前调用。按队列重建索引，淘汰或清空的记录同步释放。
        if changed is not None:
            self._encoded.pop(id(changed), None)
        encoded = {}
        for item in self._records:
            key = id(item)
            encoded[key] = self._encoded.get(key) or json.dumps(
                item, ensure_ascii=False, separators=(',', ':'),
            ).encode('utf-8')
        self._encoded = encoded
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            temporary = self._path + '.tmp'
            with open(temporary, 'wb') as file:
                file.write(b'[')
                for index, blob in enumerate(encoded.values()):
                    if index:
                        file.write(b',')
                    file.write(blob)
                file.write(b']')
            os.replace(temporary, self._path)
        except OSError:
            pass

    def _find(self, run_id: str) -> dict | None:
        return next((item for item in reversed(self._records) if item.get('run_id') == run_id), None)

    def total_usage(self, run_id: str, fallback: dict | None = None) -> dict:
        """合并一次调用中各轮模型上报的用量，缺少分次计量时才使用最终结果。"""
        record = self._find(run_id)
        if not record:
            return _usage(fallback)
        return _aggregate(record.get('attempts') or [], fallback or record.get('usage'))

    def start(self, run_id: str, *, kind: str, session_id: str, consumer_plugin: str, request: dict):
        now = time.time()
        self._records.append(self._safe({
            'run_id': run_id, 'kind': kind, 'status': 'running',
            'session_id': str(session_id or ''),
            'consumer_plugin': str(consumer_plugin or ''),
            'started_at': now, 'finished_at': None, 'duration_ms': None,
            'ttfb_ms': None, 'tokens_per_second': None,
            'request': {'stream': kind == 'stream', **request}, 'response': None, 'usage': {},
            'attempts': [], 'tools': [], 'events': [], 'error': '',
        }))
        self._save()

    def event(self, run_id: str, event_type: str, data: dict | None = None):
        record = self._find(run_id)
        if record is None:
            return
        record['events'].append(self._safe({'time': time.time(), 'type': event_type, 'data': data or {}}))
        record['events'] = record['events'][-200:]
        self._save(record)

    def attempt_start(self, run_id: str, provider: dict, model: str, payload: dict,
                      *, request_bytes: int | None = None, endpoint: str = '') -> str:
        record = self._find(run_id)
        attempt_id = f"{run_id}:{len(record.get('attempts', [])) + 1 if record else 1}"
        if record is not None:
            record['attempts'].append(self._safe({
                'id': attempt_id, 'provider_id': provider.get('id', ''),
                'provider_name': provider.get('name', ''), 'model': model,
                'endpoint': endpoint or provider.get('base_url') or '',
                'request_headers': {
                    'Content-Type': 'application/json',
                    'Authorization': '********',
                },
                'response_headers': {},
                'started_at': time.time(), 'duration_ms': None, 'ttfb_ms': None,
                'http_status': None, 'request_bytes': request_bytes if request_bytes is not None else len(
                    json.dumps(payload, ensure_ascii=False, default=str).encode('utf-8')
                ),
                'response_bytes': None, 'request': payload, 'response': None,
                'usage': {}, 'status': 'running', 'error': '',
            }))
            self._save(record)
        return attempt_id

    def attempt_finish(self, run_id: str, attempt_id: str, *, status: str, http_status: int | None,
                       response=None, usage: dict | None = None, error: str = '',
                       ttfb_ms: int | None = None, response_headers: dict | None = None):
        record = self._find(run_id)
        if record is None:
            return
        attempt = next((item for item in record['attempts'] if item.get('id') == attempt_id), None)
        if attempt is None:
            return
        attempt['duration_ms'] = round((time.time() - attempt['started_at']) * 1000)
        attempt['ttfb_ms'] = ttfb_ms
        attempt['http_status'] = http_status
        attempt['response_headers'] = self._safe(response_headers or {}, key='response_headers')
        attempt['response'] = self._safe(response, key='response')
        attempt['response_bytes'] = len(json.dumps(response, ensure_ascii=False, default=str).encode('utf-8')) if response is not None else 0
        if not usage and isinstance(response, dict):
            usage = response.get('usage') or response.get('usageMetadata')
        attempt['usage'] = _usage(usage)
        completion_tokens = _counts(attempt['usage'])[1]
        generation_ms = attempt['duration_ms'] - int(ttfb_ms or 0)
        attempt['tokens_per_second'] = (
            round(completion_tokens / (generation_ms / 1000), 2)
            if completion_tokens and generation_ms > 0 else None
        )
        attempt['status'] = status
        attempt['error'] = self._safe(str(error or ''), key='error')[:2000]
        if record.get('ttfb_ms') is None and ttfb_ms is not None:
            record['ttfb_ms'] = ttfb_ms
        self._save(record)

    def fail_running_attempt(self, run_id: str, error: str):
        record = self._find(run_id)
        if record is None:
            return
        attempt = next((item for item in reversed(record['attempts']) if item.get('status') == 'running'), None)
        if attempt is not None:
            self.attempt_finish(
                run_id, attempt['id'], status='error', http_status=attempt.get('http_status'),
                error=error,
            )

    def tool_start(self, run_id: str, name: str, arguments: dict) -> str:
        record = self._find(run_id)
        tool_id = f"tool-{len(record.get('tools', [])) + 1 if record else 1}"
        if record is not None:
            record['tools'].append(self._safe({
                'id': tool_id, 'name': str(name), 'arguments': arguments,
                'started_at': time.time(), 'duration_ms': None, 'status': 'running',
                'result': None, 'error': '',
            }))
            self._save(record)
        return tool_id

    def tool_finish(self, run_id: str, tool_id: str, *, result=None, error: str = ''):
        record = self._find(run_id)
        if record is None:
            return
        tool = next((item for item in record['tools'] if item.get('id') == tool_id), None)
        if tool is None:
            return
        tool['duration_ms'] = round((time.time() - tool['started_at']) * 1000)
        tool['status'] = 'error' if error else 'success'
        tool['result'] = self._safe(result, key='result')
        tool['error'] = self._safe(str(error or ''), key='error')[:2000]
        self._save(record)

    def finish(self, run_id: str, *, response=None, usage: dict | None = None, error: str = ''):
        record = self._find(run_id)
        if record is None:
            return
        record['finished_at'] = time.time()
        record['duration_ms'] = round((record['finished_at'] - record['started_at']) * 1000)
        record['status'] = 'error' if error else 'success'
        record['response'] = self._safe(response, key='response')
        record['usage'] = self.total_usage(run_id, usage)
        record['error'] = self._safe(str(error or ''), key='error')[:4000]
        completion_tokens = _counts(record['usage'])[1]
        generation_ms = record['duration_ms'] - int(record.get('ttfb_ms') or 0)
        if completion_tokens and generation_ms > 0:
            record['tokens_per_second'] = round(completion_tokens / (generation_ms / 1000), 2)
        self._save(record)

    def page(
        self, *, page: int = 1, page_size: int = 20,
        status: str = '', provider: str = '', search: str = '',
    ) -> dict:
        """返回过滤后的日志摘要分页。"""
        values = list(reversed(self._records))
        if status:
            values = [item for item in values if item.get('status') == status]
        if provider:
            values = [item for item in values if any(
                provider in {attempt.get('provider_id'), attempt.get('provider_name')}
                for attempt in item.get('attempts', [])
            )]
        if search:
            needle = search.lower()
            values = [item for item in values if needle in json.dumps(item, ensure_ascii=False).lower()]
        size = max(1, min(int(page_size), 100))
        total = len(values)
        pages = max(1, (total + size - 1) // size)
        current = max(1, min(int(page), pages))
        start = (current - 1) * size
        return {
            'items': [self._summary(item) for item in values[start:start + size]],
            'page': current,
            'page_size': size,
            'pages': pages,
            'total': total,
        }

    def list(self, *, limit: int = 100, status: str = '', provider: str = '', search: str = '') -> list[dict]:
        """兼容旧版的限量日志列表。"""
        items: list[dict] = self.page(
            page=1, page_size=limit, status=status, provider=provider, search=search,
        )['items']
        return items

    def get(self, run_id: str) -> dict | None:
        value = self._find(run_id)
        return copy.deepcopy(value) if value else None

    def clear(self):
        self._records.clear()
        self._save()

    def stats(self) -> dict:
        completed = [item for item in self._records if item.get('duration_ms') is not None]
        successful = [item for item in completed if item.get('status') == 'success']
        return {
            'total': len(self._records), 'running': sum(item.get('status') == 'running' for item in self._records),
            'success_rate': round(len(successful) * 100 / len(completed), 1) if completed else 0,
            'average_duration_ms': round(sum(item['duration_ms'] for item in completed) / len(completed)) if completed else 0,
            'total_tokens': sum(_counts(item.get('usage') or {})[2] for item in completed),
        }

    @staticmethod
    def _summary(item: dict) -> dict:
        attempts = item.get('attempts', [])
        last = attempts[-1] if attempts else {}
        return {key: copy.deepcopy(item.get(key)) for key in (
            'run_id', 'kind', 'status', 'session_id', 'consumer_plugin', 'started_at',
            'finished_at', 'duration_ms', 'ttfb_ms', 'tokens_per_second', 'usage', 'error',
        )} | {
            'provider_id': last.get('provider_id', ''), 'provider_name': last.get('provider_name', ''),
            'model': last.get('model', ''), 'attempt_count': len(attempts),
            'tool_count': len(item.get('tools', [])),
            'endpoint': last.get('endpoint', ''), 'http_status': last.get('http_status'),
            'request_bytes': last.get('request_bytes', 0),
            'response_bytes': last.get('response_bytes', 0),
        }
