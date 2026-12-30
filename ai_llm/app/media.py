"""内容审核和图片生成 API。"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from typing import TYPE_CHECKING, Any

import aiohttp

from .policy import AIProviderError, AIServiceError
from .providers import _provider_endpoint, _provider_headers


class MediaMixin:
    if TYPE_CHECKING:
        _config: dict
        _managed_post: Any
        _native_usage: Any
        _provider: Any

    async def moderate(
        self, text: str, *, provider_id: str = '', model: str = 'omni-moderation-latest', consumer_plugin: str = '',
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
            async with self._managed_post(
                provider, provider['base_url'] + '/moderations', headers=headers, timeout=timeout,
                operation='moderation', model=model, consumer_plugin=consumer_plugin,
                json={'model': model, 'input': value},
            ) as response:
                raw = await response.text()
                if response.status < 200 or response.status >= 300:
                    raise AIServiceError(f'内容审核接口 HTTP {response.status}: {raw[:200]}')
        except (aiohttp.ClientError, TimeoutError) as error:
            raise AIServiceError(f'内容审核接口不可用：{error}') from error
        try:
            payload = json.loads(raw)
            await self._native_usage(provider, model, 'moderation', consumer_plugin, payload.get('usage') or {})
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
        reference_image: bytes | None = None, consumer_plugin: str = '',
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
        for provider, model in route:
            headers = _provider_headers(provider)
            try:
                if provider.get('api_type') == 'novelai' and reference_image:
                    raise AIProviderError('NovelAI 预设暂不支持参考图编辑')
                if reference_image:
                    def make_form(model=model):
                        form = aiohttp.FormData()
                        form.add_field('model', model)
                        form.add_field('prompt', value)
                        form.add_field('size', image_size)
                        form.add_field('n', '1')
                        form.add_field('image', reference_image, filename='reference.png', content_type='image/png')
                        return form

                    request = self._managed_post(
                        provider, _provider_endpoint(provider, 'image_edit_path'), headers=headers, data_factory=make_form,
                        operation='image', model=model, consumer_plugin=consumer_plugin, timeout=timeout,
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
                    request = self._managed_post(
                        provider, _provider_endpoint(provider, 'image_path'),
                        operation='image', model=model, consumer_plugin=consumer_plugin, timeout=timeout,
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
                        await self._native_usage(provider, model, 'image', consumer_plugin, {})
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
                await self._native_usage(provider, model, 'image', consumer_plugin, payload.get('usage') or {})
                item = (payload.get('data') or [])[0]
                url = str(item.get('url') or '').strip()
                encoded = str(item.get('b64_json') or '').strip()
                if not url and not encoded:
                    raise AIProviderError('接口未返回 url 或 b64_json')
                return {
                    'url': url, 'b64_json': encoded, 'provider_id': provider['id'],
                    'provider': provider.get('name') or provider['id'], 'model': model,
                }
            except (aiohttp.ClientError, TimeoutError, AttributeError, IndexError, TypeError, json.JSONDecodeError, AIProviderError) as error:
                errors.append(f"{provider.get('name') or provider['id']}/{model}: {error}")
        raise AIServiceError('所有生图接口均失败：' + '；'.join(errors)[:1000])
