"""原生请求构造、附件格式检查、生成结果和用量解析。"""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

import aiohttp

_MB = 1024 * 1024

# 音频类型与陪伴插件接收的扩展名保持一致，不依赖操作系统的 MIME 注册表。
_FILE_TYPES = {
    '.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.mpga': 'audio/mpeg', '.mpeg': 'audio/mpeg',
    '.m4a': 'audio/mp4', '.ogg': 'audio/ogg', '.flac': 'audio/flac', '.webm': 'audio/webm',
    '.md': 'text/markdown', '.csv': 'text/csv',
}


def _text(value: object, name: str, limit: int = 100_000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f'{name}必须是非空文本，最多 {limit} 个字符')
    return value.strip()


def _consumer(name: str) -> str:
    return _text(name, '调用方插件', 160)


def _upload(data: bytes, name: str, *, mime: str = '', **fields) -> aiohttp.FormData:
    form = aiohttp.FormData()
    for key, value in fields.items():
        if value:
            form.add_field(key, value)
    form.add_field('file', data, filename=name, content_type=mime or mimetypes.guess_type(name)[0] or 'application/octet-stream')
    return form


def _file_info(content: bytes, filename: str, *, limit: int) -> tuple[str, str]:
    if not isinstance(content, bytes) or not 0 < len(content) <= limit * _MB:
        raise ValueError(f'需要非空文件字节，大小不超过 {limit} MiB')
    name = Path(_text(filename, '文件名', 256).replace('\\', '/')).name
    if not name or not name.isprintable():
        raise ValueError('无效文件名')
    mime = _FILE_TYPES.get(Path(name).suffix.lower())
    return name, mime or mimetypes.guess_type(name)[0] or 'application/octet-stream'


def _gemini_request(prompt: str, file: bytes = b'', mime: str = '') -> dict:
    parts: list[dict] = [{'text': prompt}]
    if file:
        parts.append({'inlineData': {'mimeType': mime, 'data': base64.b64encode(file).decode('ascii')}})
    return {'contents': [{'role': 'user', 'parts': parts}]}


def _gemini_candidate(data: dict) -> dict:
    candidates: list[dict] = data.get('candidates') or [{}]
    return candidates[0]


def _generation(data: dict, gemini: bool) -> tuple[str, list[dict]]:
    text, references = [], []
    if gemini:
        candidate = _gemini_candidate(data)
        for part in candidate.get('content', {}).get('parts', []):
            if not part.get('thought'):
                text.append(part.get('text') or '')
        for chunk in candidate.get('groundingMetadata', {}).get('groundingChunks', []):
            references.append(chunk.get('web') or {})
    else:
        for item in data.get('output', []):
            if item.get('type') == 'web_search_call':
                references.extend(item.get('action', {}).get('sources') or [])
            if item.get('type') == 'message':
                for part in item.get('content', []):
                    if part.get('type') == 'output_text':
                        text.append(part.get('text') or '')
                        references.extend(part.get('annotations') or [])
    sources: dict[str, dict] = {}
    for ref in references:
        url = ref.get('url') or ref.get('uri') or ''
        if url.startswith(('https://', 'http://')):
            sources[url] = {'url': url, 'title': ref.get('title') or sources.get(url, {}).get('title', '')}
    answer = ''.join(text) or data.get('output_text')
    return _text(answer, '模型输出', 1_000_000), list(sources.values())


def _usage(data: dict) -> dict:
    meta = data.get('usageMetadata') or {}
    if meta:
        return {'prompt_tokens': meta.get('promptTokenCount', 0),
                'completion_tokens': meta.get('candidatesTokenCount', 0) + meta.get('thoughtsTokenCount', 0),
                'cached_tokens': meta.get('cachedContentTokenCount', 0),
                'total_tokens': meta.get('totalTokenCount', 0)}
    return data.get('usage') or (data.get('meta') or {}).get('tokens') or {}
