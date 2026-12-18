"""验证面板请求并构造发往 QQ 机器人的 HTTP 请求。"""

import asyncio
import base64
import json
import re
from urllib.parse import parse_qsl, quote, unquote

from aiohttp import FormData
from multidict import CIMultiDict
from yarl import URL

from .extra_catalog import PLATFORM_ROUTES

METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS')
ORIGINS = {
    'production': 'https://api.bot.qq.com',
    'legacy': 'https://api.sgroup.qq.com',
    'sandbox': 'https://sandbox.api.sgroup.qq.com',
}
TOKEN_ROUTE = '/app/getAppAccessToken'
BODY_LIMIT = 8 * 1024 * 1024
FILE_LIMIT = 5 * 1024 * 1024
_PATH_VARIABLE = re.compile(r'\{([a-zA-Z_][a-zA-Z0-9_]*)\}')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+")
_PART_NAME = re.compile(r'[a-zA-Z0-9_.\[\]-]+')
_FORBIDDEN_HEADERS = {
    'host',
    'content-length',
    'transfer-encoding',
    'connection',
    'proxy-connection',
    'keep-alive',
    'upgrade',
    'te',
    'trailer',
    'expect',
    'proxy-authorization',
}
SENSITIVE_HEADERS = {'authorization', 'cookie', 'set-cookie', 'x-api-key', 'x-access-token', 'x-auth-token'}


def string(value, label, limit, *, required=False, strip=True):
    if not isinstance(value, str):
        raise ValueError(f'{label}必须是字符串')
    value = value.strip() if strip else value
    if len(value) > limit:
        raise ValueError(f'{label}最多 {limit} 个字符')
    if required and not value:
        raise ValueError(f'请填写{label}')
    try:
        value.encode('utf-8')
    except UnicodeError as exc:
        raise ValueError(f'{label}含有无效字符') from exc
    return value


def _pairs(value, label, value_limit):
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError(f'{label}最多 100 项')
    result = []
    for row in value:
        if not isinstance(row, dict):
            raise ValueError(f'{label}格式无效')
        name = string(row.get('name', ''), f'{label}名称', 256, required=True)
        item = string(row.get('value', ''), f'{label}值', value_limit, strip=False)
        result.append({'name': name, 'value': item})
    return result


def _invalid_constant(value):
    raise ValueError(value)


def _json_body(raw):
    try:
        return json.loads(raw, parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError('请求体须为有效 JSON') from exc


def _route_parts(route):
    path, _, query = route.partition('?')
    decoded = unquote(path)
    if (
        not path.startswith('/')
        or decoded.startswith('//')
        or '\\' in decoded
        or '#' in route
        or _CONTROL.search(unquote(route))
        or any(segment in ('.', '..') for segment in decoded.split('/'))
    ):
        raise ValueError('请填写以 / 开头的 QQ API 路由，路径不能包含跳转片段')
    variables = list(dict.fromkeys(_PATH_VARIABLE.findall(path)))
    if re.search(r'[{}]', _PATH_VARIABLE.sub('', path)):
        raise ValueError('路径参数格式为 {参数名}')
    inline_query = parse_qsl(query, keep_blank_values=True, max_num_fields=100)
    return path, inline_query, variables


def normalize(data):
    if not isinstance(data, dict):
        raise ValueError('请求配置格式无效')
    target = string(data.get('target', 'qq'), '请求目标', 20)
    if target not in ('qq', 'framework', 'platform'):
        raise ValueError('请求目标无效')
    method = string(data.get('method', 'GET'), 'HTTP 方法', 10).upper()
    if method not in METHODS:
        raise ValueError('不支持此 HTTP 方法')
    origin = string(data.get('origin', 'auto'), '调用环境', 20)
    auth = string(data.get('auth', 'bot'), '鉴权方式', 20)
    if origin not in ('auto', *ORIGINS) or auth not in ('bot', 'manual'):
        raise ValueError('调用环境或鉴权方式无效')
    route = string(data.get('route', ''), 'API 路由', 2048, required=True)
    path, _, variables = _route_parts(route)
    if target == 'platform' and (method, route) not in PLATFORM_ROUTES:
        raise ValueError('请选择目录中已有的开放平台管理接口')
    values = data.get('path_params', {})
    if not isinstance(values, dict):
        raise ValueError('路径参数格式无效')
    path_params = {name: string(values.get(name, ''), name, 1024) for name in variables}
    query = _pairs(data.get('query', []), '查询参数', 4096)
    pairs = _pairs(data.get('headers', []), '请求头', 8192)
    names = set()
    for pair in pairs:
        name = pair['name'].lower()
        if not _HEADER_NAME.fullmatch(name) or name in _FORBIDDEN_HEADERS or _CONTROL.search(pair['value']):
            raise ValueError(f'请求头 {name} 不可用')
        if name in names:
            raise ValueError(f'请求头 {name} 重复')
        names.add(name)
    mode = string(data.get('body_mode', 'none'), '请求体类型', 20)
    if mode not in ('none', 'json', 'multipart'):
        raise ValueError('请求体类型无效')
    if target == 'platform' and mode != ('none' if method == 'GET' else 'json'):
        raise ValueError('平台管理 GET 请求使用查询参数，POST 请求使用 JSON 对象')
    body = ''
    parsed = None
    if mode != 'none':
        body = string(data.get('body', ''), '请求体', BODY_LIMIT, required=True, strip=False)
        if len(body.encode()) > BODY_LIMIT:
            raise ValueError('请求体超过 8 MiB')
        parsed = _json_body(body)
        if target == 'platform' and not isinstance(parsed, dict):
            raise ValueError('平台管理请求体须为 JSON 对象')
        if mode == 'multipart' and not isinstance(parsed, dict):
            raise ValueError('multipart 字段须为 JSON 对象')
    if target == 'qq' and unquote(path) == TOKEN_ROUTE and (method != 'POST' or mode != 'json' or not isinstance(parsed, dict)):
        raise ValueError('访问凭证接口需要 POST 和 JSON 对象请求体')
    file_field = string(data.get('file_field', 'file_image'), '文件字段', 120)
    if mode == 'multipart' and file_field and not _PART_NAME.fullmatch(file_field):
        raise ValueError('文件字段名只能使用字母、数字、点、下划线、方括号和连字符')
    return {
        'method': method,
        'target': target,
        'route': route,
        'origin': origin,
        'auth': auth,
        'bot_id': string(data.get('bot_id', ''), '机器人 AppID', 64),
        'path_params': path_params,
        'query': query,
        'headers': pairs,
        'body_mode': mode,
        'body': body,
        'file_field': file_field,
    }


def for_storage(cfg):
    retained = [{**pair, 'value': ''} if pair['name'].lower() in SENSITIVE_HEADERS else pair for pair in cfg['headers']]
    body = cfg['body']
    if cfg['target'] == 'qq' and unquote(cfg['route'].partition('?')[0]) == TOKEN_ROUTE:
        parsed = _json_body(body)
        if 'clientSecret' in parsed:
            parsed['clientSecret'] = ''
            body = json.dumps(parsed, ensure_ascii=True, indent=2, allow_nan=False)
    return {**cfg, 'headers': retained, 'body': body}


def _multipart(raw, attachment, file_field):
    form = FormData(default_to_multipart=True, quote_fields=False)
    for name, value in _json_body(raw).items():
        if not _PART_NAME.fullmatch(name):
            raise ValueError('multipart 字段名只能使用字母、数字、点、下划线、括号和连字符')
        encoded = value if isinstance(value, str) else json.dumps(value, ensure_ascii=True, allow_nan=False)
        string(encoded, name, BODY_LIMIT, strip=False)
        form.add_field(name, encoded)
    if attachment is not None:
        if not isinstance(attachment, dict):
            raise ValueError('上传附件格式无效')
        if not file_field:
            raise ValueError('请填写附件的文件字段名')
        filename = string(attachment.get('name', ''), '文件名', 200, required=True)
        content_type = string(attachment.get('content_type') or 'application/octet-stream', '文件类型', 120)
        if re.search(r'["/\\]', filename) or _CONTROL.search(filename + content_type):
            raise ValueError('文件名或文件类型无效')
        content = attachment.get('content')
        if not isinstance(content, (bytes, bytearray)):
            # 兼容旧面板的 JSON + Base64 协议。
            encoded = string(attachment.get('base64'), '附件内容', 4 * ((FILE_LIMIT + 2) // 3))
            try:
                content = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise ValueError('附件内容无效') from exc
        if len(content) > FILE_LIMIT:
            raise ValueError('附件超过 5 MiB')
        form.add_field(file_field, content, filename=filename, content_type=content_type)
    return form


async def prepare(cfg, app, attachment):
    path, query, _ = _route_parts(cfg['route'])

    def substitute(match):
        name = match[1]
        value = cfg['path_params'][name]
        if not value:
            raise ValueError(f'请填写路径参数 {name}')
        if _CONTROL.search(value) or value in ('.', '..'):
            raise ValueError(f'路径参数 {name} 含无效字符')
        return quote(value, safe='')

    path = _PATH_VARIABLE.sub(substitute, quote(path, safe="/%:@!$&'()*+,;={}-._~"))
    token_call = unquote(path) == TOKEN_ROUTE
    if token_call and unquote(cfg['route'].partition('?')[0]) != TOKEN_ROUTE:
        raise ValueError('凭证接口须使用固定路由 /app/getAppAccessToken')
    bot = app.get_bot(cfg['bot_id']) if cfg['bot_id'] else None
    if bot is None:
        if cfg['bot_id'] and (cfg['auth'] == 'bot' or cfg['origin'] == 'auto'):
            raise ValueError(f'机器人 {cfg["bot_id"]} 未运行，请刷新列表或重新选择')
        if cfg['auth'] == 'bot':
            raise ValueError('请选择正在运行的机器人，或切换为手动请求头')
    manager = bot.token_manager if bot is not None else None
    if cfg['auth'] == 'bot' and manager is None:
        raise ValueError('机器人鉴权服务不可用')
    auth_manager = manager if cfg['auth'] == 'bot' else None
    origin = cfg['origin']
    base = ORIGINS.get(origin, manager.api_base if manager else ORIGINS['production'])
    if base not in ORIGINS.values():
        raise ValueError('机器人配置了自定义 API 域名，请选择一个 QQ 官方环境')
    headers = CIMultiDict((row['name'], row['value']) for row in cfg['headers'] if row['value'] or row['name'].lower() not in SENSITIVE_HEADERS)
    headers.setdefault('Accept', 'application/json')
    body = None
    if attachment is not None and cfg['body_mode'] != 'multipart':
        raise ValueError('请使用 multipart 请求体上传附件')
    if cfg['body_mode'] == 'json':
        body = cfg['body'].encode()
        headers.setdefault('Content-Type', 'application/json')
    elif cfg['body_mode'] == 'multipart':
        headers.popall('Content-Type', None)  # aiohttp 生成含 boundary 的 Content-Type
        body = await asyncio.to_thread(_multipart, cfg['body'], attachment, cfg['file_field'])
    if token_call:
        values = _json_body(cfg['body'])
        if auth_manager is not None:
            if values.get('appId') not in (None, '', auth_manager.appid):
                raise ValueError('使用机器人鉴权时，appId 必须与所选机器人一致')
            values.update(appId=auth_manager.appid, clientSecret=values.get('clientSecret') or auth_manager.secret)
            body = json.dumps(values, allow_nan=False).encode()
        base = 'https://bots.qq.com' if base == ORIGINS['legacy'] else ORIGINS['production']
        headers.popall('Authorization', None)
    elif auth_manager is not None:
        try:
            token = await auth_manager.get_token()
        except Exception as exc:
            raise ConnectionError('获取机器人访问凭证失败') from exc
        if not token:
            raise ConnectionError('机器人访问凭证为空，请检查机器人连接状态')
        headers['Authorization'] = f'QQBot {token}'
    query.extend((row['name'], row['value']) for row in cfg['query'])
    url = URL(base).with_path(path, encoded=True).with_query(query)
    return url, headers, body, token_call
