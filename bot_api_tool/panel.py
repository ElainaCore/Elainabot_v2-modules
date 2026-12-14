"""管理面板动态路由和 QQ OpenAPI 调用。"""

import asyncio
import json
from time import perf_counter

import aiohttp
from aiohttp import web

from web.response import error, json_body, ok

from .catalog import CATALOG
from .extra_catalog import PLATFORM_CATALOG, framework_catalog
from .request import METHODS, ORIGINS, SENSITIVE_HEADERS, for_storage, normalize, prepare, string
from .store import PresetStore

PREFIX = '/api/ext/bot-api-tool'
_RESPONSE_LIMIT = 1024 * 1024


class Panel:
    def __init__(self, app, data_dir, assets):
        self.app = app
        self.assets = assets
        self.store = PresetStore(data_dir / 'presets.sqlite3')
        self.routes = (
            ('GET', '/boot', self.bootstrap),
            ('GET', '/bots', self.bots),
            ('POST', '/run', self.run),
            ('POST', '/presets', self.save_preset),
            ('GET', '/preset', self.get_preset),
            ('PUT', '/preset', self.save_preset),
            ('DELETE', '/preset', self.delete_preset),
            ('GET', '/panel.css', self.stylesheet),
            ('GET', '/panel.js', self.script),
            ('GET', '/json-editor.js', self.editor_script),
            ('GET', '/browser-requests.js', self.browser_requests_script),
            ('GET', '/framework-routes', self.framework_routes),
        )

    async def start(self):
        await self.store.start()
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=25, sock_connect=8),
            connector=aiohttp.TCPConnector(limit=16),
            cookie_jar=aiohttp.DummyCookieJar(),
        )

    async def close(self):
        await self.session.close()

    async def stylesheet(self, _request):
        return web.FileResponse(self.assets / 'panel.css')

    async def script(self, _request):
        return web.FileResponse(self.assets / 'panel.js')

    async def editor_script(self, _request):
        return web.FileResponse(self.assets / 'json-editor.js')

    async def browser_requests_script(self, _request):
        return web.FileResponse(self.assets / 'browser-requests.js')

    def _bots(self):
        return [{'id': appid, 'name': inst.name or appid, 'origin': inst.token_manager.api_base} for appid, inst in self.app._bots.items()]

    async def bots(self, _request):
        return ok(self._bots())

    async def bootstrap(self, _request):
        return ok(
            {
                'catalog': [*CATALOG, *PLATFORM_CATALOG],
                'framework': framework_catalog(self.app),
                'presets': await self.store.list(),
                'bots': self._bots(),
                'methods': METHODS,
                'origins': ORIGINS,
            }
        )

    async def framework_routes(self, _request):
        return ok(framework_catalog(self.app))

    async def get_preset(self, request):
        preset = await self.store.get(request.query.get('id', ''))
        return ok(preset) if preset else error('已保存接口不存在', status=404)

    async def save_preset(self, request):
        data = await json_body(request)
        if data is None:
            return error('接口配置格式无效')
        try:
            preset = {
                'name': string(data.get('name', ''), '接口名称', 80, required=True),
                'quick_label': string(data.get('quick_label', ''), '测试按钮名称', 36),
                'source_id': string(data.get('source_id', ''), '模板 ID', 500),
                'request': for_storage(normalize(data.get('request'))),
            }
        except (ValueError, RecursionError) as exc:
            return error(str(exc))
        preset_id = request.query.get('id', '') if request.method == 'PUT' else None
        saved = await self.store.save(preset, preset_id)
        if saved is None:
            return error('已保存接口不存在', status=404)
        return ok(saved, status=201 if preset_id is None else 200)

    async def delete_preset(self, request):
        if await self.store.delete(request.query.get('id', '')):
            return ok()
        return error('已保存接口不存在', status=404)

    async def run(self, request):
        data = await json_body(request)
        if data is None:
            return error('请求配置格式无效')
        started = perf_counter()
        try:
            cfg = normalize(data.get('request'))
            if cfg['target'] != 'qq':
                return error('请选择 QQ OpenAPI 请求使用机器人服务端转发')
            async with asyncio.timeout(45):
                url, headers, body, token_call = await prepare(cfg, self.app, data.get('attachment'))
                async with self.session.request(cfg['method'], url, headers=headers, data=body, allow_redirects=False) as response:
                    try:
                        raw = await response.content.readexactly(_RESPONSE_LIMIT + 1)
                    except asyncio.IncompleteReadError as exc:
                        raw = exc.partial
                    truncated = len(raw) > _RESPONSE_LIMIT
                    payload = {
                        'status': response.status,
                        'reason': response.reason,
                        'url': str(url),
                        'bot_id': cfg['bot_id'] if cfg['auth'] == 'bot' else '',
                        'elapsed_ms': round((perf_counter() - started) * 1000),
                        'truncated': truncated,
                        'bytes': min(len(raw), _RESPONSE_LIMIT),
                        'headers': [{'name': name, 'value': value} for name, value in response.headers.items() if name.lower() not in SENSITIVE_HEADERS],
                        'body': _response_body(raw[:_RESPONSE_LIMIT], response.charset, token_call),
                    }
                    return ok(payload)
        except (ValueError, RecursionError) as exc:
            return error(str(exc))
        except TimeoutError:
            return error('QQ 接口请求超时', status=504)
        except ConnectionError as exc:
            return error(str(exc), status=502)
        except aiohttp.ClientError:
            return error('无法完成与 QQ 接口的 HTTP 交换', status=502)


def _response_body(raw, charset, token_call):
    try:
        decoded = raw.decode(charset or 'utf-8', errors='replace')
    except LookupError:
        decoded = raw.decode('utf-8', errors='replace')
    if not token_call or not raw:
        return decoded
    try:
        data = json.loads(decoded)
        if isinstance(data, dict):
            fields = {name: data[name] for name in ('code', 'message', 'expires_in') if name in data}
            if data.get('access_token'):
                fields['access_token'] = '••••••••'
            return json.dumps(fields, ensure_ascii=True)
    except (ValueError, RecursionError):
        pass
    return '凭证接口返回了无法解析的响应。'
