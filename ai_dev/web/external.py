"""通过框架现有 Web 端口向外部 AI 开放短期会话。"""

import asyncio
import hashlib
import json
import os
import re
import secrets
import socket
import time
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from urllib.parse import urlsplit

from aiohttp import web
from core.base.logger import EXTENSION, get_logger
from core.plugin.web_pages import register_route, unregister_route
from web.auth import _trust_forwarded

from ..runtime import use_previous_bot_binding
from ..services import config as aiconfig
from ..services import external_tools

_PREFIX = "/api/ext/aidev/external"
_MAX_BODY = 16 * 1024
_MAX_CALL_BODY = 768 * 1024
_BEARER = re.compile(r"(?i:Bearer) (ead[ks]_[A-Za-z0-9_-]{43})", re.ASCII)
_HEADERS = {"Cache-Control": "no-store"}
_TRANSPORT_ERROR = "请使用 HTTPS，或由管理员在受信任的网络中开启 HTTP 接入。"
_CLIENT_IP_ERROR = "无法确认客户端 IP。请检查反向代理或 CDN 的真实 IP 转发配置。"
_PROXY_SECRET_ENV = "ELAINA_AI_DEV_PROXY_SECRET"
_PROXY_TOKEN_HEADER = "X-Elaina-Proxy-Token"
_PROXY_IP_HEADER = "X-Elaina-Client-IP"
_PROXY_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}", re.ASCII)
_CDN_HEADERS = (
    "CDN-Loop",
    "CF-Connecting-IP",
    "CF-Connecting-IPv6",
    "CF-Pseudo-IPv4",
    "CF-Ray",
    "True-Client-IP",
    "Fastly-Client-IP",
)
_FORWARDED_HEADERS = (
    "Forwarded",
    "X-Forwarded-For",
    "X-Forwarded-Proto",
    "X-Real-IP",
    _PROXY_TOKEN_HEADER,
    _PROXY_IP_HEADER,
    *_CDN_HEADERS,
)
log = get_logger(EXTENSION, "ai_dev")


@dataclass
class _Grant:
    digest: bytes
    lifetime_seconds: int
    grant_id: str
    client_ip: str | None = None
    expires_at: float | None = None
    deadline: float | None = None


_grant: _Grant | None = None
_registered = False
_call_lock = asyncio.Lock()


def revoke() -> None:
    global _grant
    _grant = None


def _current_grant() -> _Grant | None:
    if (
        _grant is not None
        and _grant.deadline is not None
        and time.monotonic() >= _grant.deadline
    ):
        revoke()
    return _grant


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


def _authenticated(request: web.Request, *, session: bool) -> _Grant | None:
    grant = _current_grant()
    authorizations = request.headers.getall("Authorization", [])
    match = _BEARER.fullmatch(authorizations[0]) if len(authorizations) == 1 else None
    if grant is None or (grant.client_ip is not None) != session or match is None:
        return None
    return grant if secrets.compare_digest(grant.digest, _digest(match[1])) else None


def _available() -> bool:
    enabled = _registered and aiconfig.enabled()
    if not enabled:
        revoke()
    return enabled


def _normalized_ip(host: str | None) -> IPv4Address | IPv6Address | None:
    if host is None:
        return None
    try:
        address = ip_address(host)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _loopback(host: str | None) -> bool:
    if host and host.rstrip(".").lower() == "localhost":
        return True
    address = _normalized_ip(host)
    return address is not None and address.is_loopback


def _forwarded_client_ip(request: web.Request) -> str | None:
    proxy_secret = os.environ.get(_PROXY_SECRET_ENV)
    if proxy_secret is not None:
        tokens = request.headers.getall(_PROXY_TOKEN_HEADER, [])
        if (
            _PROXY_TOKEN.fullmatch(proxy_secret) is None
            or len(tokens) != 1
            or _PROXY_TOKEN.fullmatch(tokens[0]) is None
            or not secrets.compare_digest(proxy_secret, tokens[0])
        ):
            return None
        values = request.headers.getall(_PROXY_IP_HEADER, [])
    else:
        if any(
            name in request.headers
            for name in (_PROXY_TOKEN_HEADER, _PROXY_IP_HEADER, *_CDN_HEADERS)
        ):
            return None
        # 单层代理必须覆盖这个字段。代理链的末端可能是多名访客共用的 CDN 节点。
        values = request.headers.getall("X-Forwarded-For", [])

    if len(values) != 1 or "%" in values[0]:
        return None
    client = _normalized_ip(values[0].strip())
    if client is None or client.is_unspecified or client.is_loopback or client.is_multicast:
        return None
    if client.version == 4 and client.is_reserved:
        return None
    return str(client)


def _client_ip(request: web.Request) -> str | None:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    address = _normalized_ip(peer[0]) if isinstance(peer, tuple) and peer else None
    if address is None:
        return None

    forwarded = any(name in request.headers for name in _FORWARDED_HEADERS)
    if not address.is_loopback:
        return None if forwarded else str(address)
    if not forwarded:
        try:
            host = urlsplit(f"//{request.host}").hostname
        except ValueError:
            return None
        return str(address) if _loopback(host) else None

    if not _trust_forwarded():
        return None
    return _forwarded_client_ip(request)


def _network_address(request: web.Request) -> str | None:
    """从本机直接打开后台时，为同一监听端口选一个可用的网络地址。"""
    from core.application import get_app
    from core.server.http_server import _panel_hosts

    if request.secure or any(name in request.headers for name in _FORWARDED_HEADERS):
        return None
    try:
        if not _loopback(urlsplit(f"//{request.host}").hostname):
            return None
    except ValueError:
        return None
    if request.transport is None:
        return None
    local = request.transport.get_extra_info("sockname")
    peer = request.transport.get_extra_info("peername")
    if not isinstance(local, tuple) or not isinstance(peer, tuple) or not _loopback(peer[0]):
        return None
    server = getattr(get_app(), "_http_server", None)
    runner = getattr(server, "_runner", None)
    if runner is None:
        return None

    port = local[1]
    addresses = []
    for bound in runner.addresses:
        if not isinstance(bound, tuple) or bound[1] != port:
            continue
        for host in _panel_hosts(bound[0]):
            address = ip_address(host)
            if not (address.is_loopback or address.is_link_local or address.is_unspecified):
                addresses.append(address)
    if not addresses:
        return None

    preferred = None
    if any(address.version == 4 for address in addresses):
        try:
            # UDP connect 只查询本机路由，无需发送探测包或访问外部服务。
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                preferred = ip_address(probe.getsockname()[0])
        except OSError:
            pass
    address = min(
        addresses,
        key=lambda item: (not item.is_global, item != preferred, item.version),
    )
    host = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{host}:{port}{_PREFIX}"


def _secure_transport(request: web.Request) -> bool:
    if request.secure:
        return True
    peer = request.transport.get_extra_info("peername") if request.transport else None
    if not isinstance(peer, tuple) or not _loopback(peer[0]):
        return False
    # TLS 可由同机代理终止。代理必须覆盖 X-Forwarded-Proto。
    schemes = request.headers.getall("X-Forwarded-Proto", [])
    if schemes:
        return schemes == ["https"]
    if "Forwarded" in request.headers or "X-Forwarded-For" in request.headers:
        return False
    try:
        return _loopback(urlsplit(f"//{request.host}").hostname)
    except ValueError:
        return False


def _response(data: dict, status: int = 200) -> web.Response:
    headers = (
        {**_HEADERS, "WWW-Authenticate": 'Bearer realm="aidev"'}
        if status == 401
        else _HEADERS
    )
    return web.json_response(
        {"success": status < 400, **data}, status=status, headers=headers
    )


def _status(grant: _Grant | None) -> dict:
    if grant is None:
        return {
            "state": "inactive",
            "expires_at": None,
            "client_ip": None,
            "grant_id": None,
        }
    return {
        "state": "connected" if grant.client_ip is not None else "pending",
        "expires_at": grant.expires_at,
        "client_ip": grant.client_ip,
        "grant_id": grant.grant_id,
    }


def _authorize(request: web.Request, *, session: bool) -> web.Response | None:
    if not (_secure_transport(request) or aiconfig.external_http_enabled()):
        return _response({"error": _TRANSPORT_ERROR}, 403)
    if not _available():
        return _response({"error": "AI 开发助手已停用"}, 503)
    grant = _authenticated(request, session=session)
    if grant is None:
        return _response({"error": "凭据无效、已使用或已过期"}, 401)
    if session:
        client_ip = _client_ip(request)
        if client_ip is None:
            return _response({"error": _CLIENT_IP_ERROR}, 403)
        if client_ip != grant.client_ip:
            return _response({"error": "当前 IP 与兑换密钥时的 IP 不一致"}, 403)
    return None


def _reject_json_constant(value):
    raise ValueError(f"不支持的 JSON 常量: {value}")


async def _json_object(request: web.Request, limit=_MAX_BODY) -> dict:
    if request.content_type != "application/json":
        raise external_tools.OperationError("请提交 application/json 请求体", 415)
    if request.content_length is not None and request.content_length > limit:
        raise external_tools.OperationError("请求体过大", 413)
    body = bytearray()
    async for block in request.content.iter_chunked(4096):
        body.extend(block)
        if len(body) > limit:
            raise external_tools.OperationError("请求体过大", 413)
    try:
        data = json.loads(body, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        raise external_tools.OperationError("无效的 JSON 请求体") from None
    if not isinstance(data, dict):
        raise external_tools.OperationError("请求体必须是 JSON 对象")
    return data


def _access_status(request: web.Request) -> dict:
    enabled = _available()
    allow_http = aiconfig.external_http_enabled()
    transport_allowed = _secure_transport(request) or allow_http
    unavailable_reason = ""
    if not enabled:
        unavailable_reason = "AI 开发助手已停用"
    elif not transport_allowed:
        unavailable_reason = _TRANSPORT_ERROR
    return {
        **_status(_current_grant()),
        "available": enabled and transport_allowed,
        "allow_http": allow_http,
        "network_address": _network_address(request),
        "unavailable_reason": unavailable_reason,
    }


async def _get_access(request: web.Request) -> web.Response:
    return _response(_access_status(request))


async def _set_transport(request: web.Request) -> web.Response:
    try:
        data = await _json_object(request)
    except external_tools.OperationError as error:
        return _response({"error": str(error)}, error.status)
    allow_http = data.get("allow_http")
    if type(allow_http) is not bool:
        return _response({"error": "请选择开启或关闭 HTTP 接入"}, 400)
    if allow_http != aiconfig.external_http_enabled():
        try:
            aiconfig.set_runtime({"external_allow_http": allow_http})
        except OSError:
            log.exception("保存外部 AI 接入设置失败")
            return _response({"error": "保存外部接入设置失败"}, 500)
        revoke()
        log.info("管理员已%s HTTP 接入，现有接入授权已撤销", "开启" if allow_http else "关闭")
    return _response(_access_status(request))


async def _issue(request: web.Request) -> web.Response:
    global _grant
    try:
        data = await _json_object(request)
    except external_tools.OperationError as error:
        return _response({"error": str(error)}, error.status)
    if not (_secure_transport(request) or aiconfig.external_http_enabled()):
        return _response({"error": _TRANSPORT_ERROR}, 403)
    if not _available():
        return _response({"error": "AI 开发助手已停用"}, 503)
    hours = data.get("hours")
    if type(hours) is not int or not 1 <= hours <= 24:
        return _response({"error": "有效期必须为 1–24 小时（整数）"}, 400)
    key = f"eadk_{secrets.token_urlsafe(32)}"
    _grant = _Grant(_digest(key), hours * 3600, secrets.token_hex(12))
    log.info("管理员已签发外部 AI 接入密钥，兑换后有效 %s 小时", hours)
    return _response({**_access_status(request), "key": key}, 201)


async def _revoke(request: web.Request) -> web.Response:
    revoke()
    log.info("管理员已撤销外部 AI 接入授权")
    return await _get_access(request)


async def _exchange(request: web.Request) -> web.Response:
    denied = _authorize(request, session=False)
    if denied is not None:
        return denied
    client_ip = _client_ip(request)
    if client_ip is None:
        return _response({"error": _CLIENT_IP_ERROR}, 403)
    # 换票在事件循环中的同一个同步段完成，并发请求只能成功一次。
    grant = _grant
    assert grant is not None
    token = f"eads_{secrets.token_urlsafe(32)}"
    grant.digest = _digest(token)
    grant.client_ip = client_ip
    grant.expires_at = time.time() + grant.lifetime_seconds
    grant.deadline = time.monotonic() + grant.lifetime_seconds
    log.info("外部 AI 已兑换接入会话")
    return _response(
        {"access_token": token, "token_type": "Bearer", "expires_at": grant.expires_at},
        201,
    )


async def _list_tools(request: web.Request) -> web.Response:
    denied = _authorize(request, session=True)
    return (
        denied
        if denied is not None
        else _response({"tools": external_tools.tool_schemas()})
    )


async def _list_interfaces(request: web.Request) -> web.Response:
    denied = _authorize(request, session=True)
    if denied is not None:
        return denied
    return _response({"interfaces": external_tools.framework_interfaces()})


async def _call_tool(request: web.Request) -> web.Response:
    denied = _authorize(request, session=True)
    if denied is not None:
        return denied
    try:
        data = await _json_object(request, _MAX_CALL_BODY)
        name, args = data.get("name"), data.get("arguments", {})
        call = external_tools.resolve_call(name, args)
    except external_tools.OperationError as error:
        return _response({"error": str(error)}, error.status)
    denied = _authorize(request, session=True)
    if denied is not None:
        return denied
    if _call_lock.locked():
        return _response({"error": "已有外部操作正在执行"}, 409)
    async with _call_lock:
        log.info("外部 AI 调用框架工具: %s", name)
        try:
            return _response({"result": await call(**args)})
        except external_tools.OperationError as error:
            return _response({"error": str(error)}, error.status)
        except Exception:
            log.exception("外部 AI 工具执行失败: %s", name)
            return _response(
                {"error": "框架工具执行失败，请查看框架日志及当前状态"}, 500
            )


_ROUTES = (
    ("POST", "/settings", _set_transport, True),
    ("GET", "/access", _get_access, True),
    ("POST", "/access", _issue, True),
    ("DELETE", "/access", _revoke, True),
    ("POST", "/session", _exchange, False),
    ("GET", "/tools", _list_tools, False),
    ("GET", "/interfaces", _list_interfaces, False),
    ("POST", "/call", use_previous_bot_binding(_call_tool), False),
)


def start() -> None:
    global _registered
    for method, path, handler, admin_only in _ROUTES:
        register_route(method, _PREFIX + path, handler, auth=admin_only)
    _registered = True


def stop() -> None:
    global _registered
    _registered = False
    revoke()
    for method, path, _, _ in _ROUTES:
        unregister_route(method, _PREFIX + path)
