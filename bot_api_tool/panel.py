"""管理面板动态路由和 QQ OpenAPI 调用。"""

import asyncio
import json
from time import perf_counter

import aiohttp
from aiohttp import web

from web.response import error, ok

from .catalog import CATALOG
from .extra_catalog import PLATFORM_CATALOG, framework_catalog
from .request import FILE_LIMIT, METHODS, ORIGINS, SENSITIVE_HEADERS, for_storage, normalize, prepare, string
from .store import PresetStore

PREFIX = '/api/ext/bot-api-tool'
_RESPONSE_LIMIT = 1024 * 1024
_OFFLOAD_SIZE = 128 * 1024


def _parse_request(raw, *, preset=False, attachment=None):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError('请求配置不是有效的 JSON') from exc
    if not isinstance(data, dict):
        raise ValueError('请求配置格式无效')
    # multipart 的 request 字段直接包含配置，旧版 JSON 请求使用外层对象。
    if attachment is not None:
        data = {'request': data, 'attachment': attachment}
    cfg = normalize(data.get('request'))
    if preset:
        return {
            'name': string(data.get('name', ''), '接口名称', 80, required=True),
            'quick_label': string(data.get('quick_label', ''), '测试按钮名称', 36),
            'source_id': string(data.get('source_id', ''), '模板 ID', 500),
            'request': for_storage(cfg),
        }
    attachment = data.get('attachment')
    if attachment is not None and cfg['body_mode'] != 'multipart':
        raise ValueError('附带文件时请使用 multipart/form-data 请求体')
    return cfg, attachment


async def _read_part(part, limit, label):
    data = bytearray()
    while chunk := await part.read_chunk(64 * 1024):
        if len(data) + len(chunk) > limit:
            raise ValueError(f'{label}超过 {limit // (1024 * 1024)} MiB')
        data.extend(chunk)
    return data


async def _read_request(request, *, preset=False):
    if not preset and request.content_type == 'multipart/form-data':
        # 分块读取原始附件，避免在浏览器和服务端同时持有 Base64、JSON 和二进制副本。
        reader = await request.multipart()
        raw = attachment = None
        async for part in reader:
            if not isinstance(part, aiohttp.BodyPartReader):
                raise ValueError('请上传一个请求配置和一个附件')
            if part.name == 'request' and raw is None:
                raw = await _read_part(part, 20 * 1024 * 1024, '请求配置')
            elif part.name == 'attachment' and attachment is None:
                attachment = {
                    'name': part.filename or '',
                    'content_type': part.headers.get('Content-Type'),
                    'content': await _read_part(part, FILE_LIMIT, '附件'),
                }
            else:
                raise ValueError('请求字段重复或无法识别')
        if raw is None or attachment is None:
            raise ValueError('缺少请求配置或附件')
        return await asyncio.to_thread(_parse_request, raw, attachment=attachment)
    raw = await request.read()
    if len(raw) >= _OFFLOAD_SIZE:
        return await asyncio.to_thread(_parse_request, raw, preset=preset)
    return _parse_request(raw, preset=preset)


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
        if not preset:
            return error('已保存接口不存在', status=404)
        return await asyncio.to_thread(ok, preset)

    async def save_preset(self, request):
        try:
            preset = await _read_request(request, preset=True)
        except (ValueError, RecursionError) as exc:
            return error(str(exc))
        preset_id = request.query.get('id', '') if request.method == 'PUT' else None
        saved = await self.store.save(preset, preset_id)
        if saved is None:
            return error('已保存接口不存在', status=404)
        return await asyncio.to_thread(ok, saved, status=201 if preset_id is None else 200)

    async def delete_preset(self, request):
        if await self.store.delete(request.query.get('id', '')):
            return ok()
        return error('已保存接口不存在', status=404)

    async def run(self, request):
        try:
            cfg, attachment = await _read_request(request)
            started = perf_counter()
            if cfg['target'] != 'qq':
                return error('请选择 QQ OpenAPI 请求使用机器人服务端转发')
            async with asyncio.timeout(45):
                url, headers, body, token_call = await prepare(cfg, self.app, attachment)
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
                    if len(raw) >= _OFFLOAD_SIZE:
                        return await asyncio.to_thread(ok, payload)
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
            fields = {name: data[name] for name in ('err_code', 'err_msg', 'code', 'message', 'expires_in') if name in data}
            if data.get('access_token'):
                fields['access_token'] = '••••••••'
            return json.dumps(fields, ensure_ascii=True)
    except (ValueError, RecursionError):
        pass
    return '凭证接口返回了无法解析的响应。'
