"""只分发给已加载插件注册的接口，不转发面板身份、HTTP 凭据或外部地址。"""

import asyncio
import json
import re

from aiohttp import web
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from core.plugin.bot_scope import current_allowed_bots, use_plugin_scope
from core.plugin.web_pages import get_routes, match_route

from ..runtime import LEGACY_PLUGIN_NAMES
from ..storage.repository import _safe_persist
from .external_schema import (
    NAME,
    OBJECT,
    OperationError,
    Tool,
    choices,
    integer,
    string,
)

_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_PREFIX = "/api/ext/"
_RESERVED = {"aidev", "ai-service", "ai_dev", "ai_llm"}
_LIMIT = 64 * 1024


def _owned(entry, owner):
    from core.application import get_app

    if (
        not entry
        or not owner
        or entry["owner"] != owner
        or owner in LEGACY_PLUGIN_NAMES
    ):
        return False
    scope = entry.get("_scope")
    manager = getattr(get_app(), "plugin_manager", None)
    return bool(
        manager
        and scope
        and scope[0] is manager
        and scope[1] == owner
        and owner in manager.plugins
        and entry["path"][len(_PREFIX) :].split("/", 1)[0].casefold() not in _RESERVED
    )


def _reason(entry):
    if current_allowed_bots() is not None:
        return "调用需要框架全局机器人权限"
    if not entry["_scope"][0].plugins[entry["owner"]].enabled:
        return "插件未启用"
    if entry["method"] not in (*_METHODS, "*"):
        return "不支持此请求方法"
    if entry["auth"] and getattr(entry["handler"], "__ai_access__", False) is not True:
        return "面板鉴权路由未由插件明确开放给外部 AI"
    return ""


async def list_plugin_routes(
    plugin=None, method=None, keyword="", page=1, *, can_call=False
):
    routes = []
    for item in get_routes():
        owner, path = item["owner"], item["path"]
        if (
            not owner
            or (plugin and plugin != owner)
            or (method and item["method"] not in (method, "*"))
        ):
            continue
        if keyword.casefold() not in (owner + " " + path).casefold():
            continue
        entry = match_route(item["method"], path)
        if not _owned(entry, owner):
            continue
        reason = _reason(entry) if can_call else "需要允许读写并授权插件路由"
        routes.append({**item, "callable": not reason, "reason": reason})
    start = (page - 1) * 50
    return {"routes": routes[start : start + 50], "total": len(routes), "page": page}


class _PluginRequest(dict):
    """仅提供常用的查询及 JSON 接口，不持有原始请求或服务器连接。"""

    def __init__(self, method, path, query, body):
        super().__init__()
        self.method = method
        self.path = path
        self.rel_url = URL.build(path=path, query=query)
        self.query = self.rel_url.query
        self.query_string = self.rel_url.query_string
        self.path_qs = str(self.rel_url)
        self.match_info = {"tail": path[len(_PREFIX) :]}
        self.cookies = {}
        self.remote = None
        self._body = (
            b""
            if body is None
            else json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        )
        self.content_length = len(self._body)
        self.can_read_body = self.body_exists = body is not None
        self.content_type = (
            "application/json" if self.body_exists else "application/octet-stream"
        )
        self.headers = CIMultiDictProxy(
            CIMultiDict({"Content-Type": self.content_type})
        )

    async def read(self):
        return self._body

    async def text(self):
        return self._body.decode()

    async def json(self, *, loads=json.loads):
        return loads(await self.text())


def _masked(value):
    if isinstance(value, dict):
        return {
            k: "[redacted]"
            if re.search(r"(?i)token|credential|private[_-]?key|session[_-]?id", k)
            else _masked(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"\bead[a-z]_[\w-]+", "[redacted]", value)
    return value


def _result(response):
    status = response.status
    result = {"status": status, "ok": 200 <= status < 300}
    if (
        not isinstance(response, web.Response)
        or response.prepared
        or not isinstance(response.body, (bytes, bytearray, type(None)))
        or len(response.body or b"") > _LIMIT
        or "Content-Disposition" in response.headers
        or 300 <= status < 400
    ):
        return {**result, "omitted": "不返回流、文件、跳转或超过 64 KiB 的响应"}
    if not response.body:
        return result
    mime = response.content_type.lower()
    if (
        mime != "text/plain"
        and mime != "application/json"
        and not mime.endswith("+json")
    ):
        return {**result, "omitted": "仅支持 JSON 和纯文本响应"}
    try:
        data = response.text if mime == "text/plain" else json.loads(response.text)
        if isinstance(data, dict) and any(
            data.get(k) is False for k in ("ok", "success")
        ):
            result["ok"] = False
        result["body"] = _masked(_safe_persist(data))
        json.dumps(result, allow_nan=False)
    except (LookupError, ValueError, RecursionError):
        return {
            "status": status,
            "ok": False,
            "omitted": "无法解析响应，操作可能已经执行",
        }
    return result


async def call_plugin_route(plugin, method, path, query=None, body=None):
    if (
        not path.startswith(_PREFIX)
        or any(c in path for c in "\\?#%*:")
        or any(not c.isprintable() for c in path)
        or any(
            part in ("", ".", "..")
            for part in path[len(_PREFIX) :].removesuffix("/").split("/")
        )
    ):
        raise OperationError("请传已注册的 /api/ext/ 具体路径，查询参数单独传入 query")
    entry = match_route(method, path)
    if not _owned(entry, plugin):
        raise OperationError("此插件未注册该路由", 404)
    reason = _reason(entry)
    if reason:
        raise OperationError(reason, 403)
    if method == "GET" and body is not None:
        raise OperationError("GET 仅支持 query")
    if query and any(type(v) not in (str, int, bool) for v in query.values()):
        raise OperationError("query 的值只支持字符串、整数和布尔值")
    params = {
        k: str(v).lower() if type(v) is bool else str(v)
        for k, v in (query or {}).items()
    }
    try:
        request = _PluginRequest(method, path, params, body)
        if len(request.path_qs) > 8192 or request.content_length > _LIMIT:
            raise OperationError("路径与查询最多 8192 字符，正文最多 64 KiB", 413)
    except (UnicodeError, OverflowError):
        raise OperationError("请求编码无效") from None
    with use_plugin_scope(entry["_scope"]):
        try:
            async with asyncio.timeout(10):
                response = await entry["handler"](request)
        except web.HTTPException as exc:
            response = exc
        except TimeoutError:
            raise OperationError(
                "插件路由超时，先核对执行结果，勿直接重试", 504
            ) from None
        except Exception:
            raise OperationError(
                "插件执行失败或依赖完整 HTTP 环境，请先核对执行结果", 502
            ) from None
    if not isinstance(response, web.StreamResponse):
        raise OperationError("插件没有返回 HTTP 响应，请先核对执行结果", 502)
    return _result(response)


ROUTE_TOOLS = {
    "list_plugin_routes": Tool(
        list_plugin_routes,
        "按插件、方法和关键词查询实时注册路由、认证要求及当前可调用性，每页 50 条。",
        optional={
            "plugin": NAME,
            "method": choices(*_METHODS),
            "keyword": string(128),
            "page": integer(1, 10000),
        },
        read_only=True,
    ),
    "call_plugin_route": Tool(
        call_plugin_route,
        "调用本机插件开放的路由，必须先查注册表。会真实执行，GET 也可能修改状态。仅接收查询和 JSON 对象。",
        {
            "plugin": NAME,
            "method": choices(*_METHODS),
            "path": string(1024, minLength=10),
        },
        {"query": OBJECT, "body": OBJECT},
    ),
}
