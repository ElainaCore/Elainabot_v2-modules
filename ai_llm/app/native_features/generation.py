"""带来源的原生联网搜索和内联文件理解。"""
from __future__ import annotations

import base64

from .client import NativeClient
from .payloads import _file_info, _gemini_request, _generation, _text, _usage


class GenerationMixin(NativeClient):
    async def web_search(
        self, query: str, *, provider_id: str = '', model: str = '', consumer_plugin: str = '',
    ) -> dict:
        route = self._route('search', consumer_plugin, provider_id, model)
        query = _text(query, '检索词')
        if route.gemini:
            body = {**_gemini_request(query), 'tools': [{'google_search': {}}]}
        else:
            body = {'model': route.model, 'input': query, 'store': False, 'tools': [{'type': 'web_search'}],
                    'tool_choice': 'required', 'include': ['web_search_call.action.sources']}
        data, _, _ = await self._native_call(route, json=body)
        text, sources = _generation(data, route.gemini)
        if not sources:
            raise ValueError('搜索接口未返回可核验的来源')
        return route.result(text=text, sources=sources, usage=_usage(data))

    async def understand_file(
        self, file: bytes, *, filename: str, prompt: str = '请总结文件内容。',
        provider_id: str = '', model: str = '', consumer_plugin: str = '',
    ) -> dict:
        route = self._route('file', consumer_plugin, provider_id, model)
        name, mime = _file_info(file, filename, limit=20)
        prompt = _text(prompt, '文件提问')
        if route.gemini:
            body = _gemini_request(prompt, file, mime)
        else:
            url = f'data:{mime};base64,' + base64.b64encode(file).decode('ascii')
            if mime.startswith('audio/'):
                part = {'type': 'input_audio', 'audio_url': url}
            elif mime.startswith('image/'):
                part = {'type': 'input_image', 'image_url': url}
            else:
                part = {'type': 'input_file', 'filename': name, 'file_data': url}
            body = {'model': route.model, 'store': False, 'input': [
                {'role': 'user', 'content': [part, {'type': 'input_text', 'text': prompt}]},
            ]}
        data, _, _ = await self._native_call(route, json=body)
        text, _ = _generation(data, route.gemini)
        return route.result(text=text, usage=_usage(data))
