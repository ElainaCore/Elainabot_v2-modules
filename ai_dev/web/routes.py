"""Web 面板路由: 侧边栏页面 + /api/ext/aidev/* 接口 (config/models/sessions/history/chat/calls/stream/clear)。"""

import asyncio
import base64
import json
import re
import time

from aiohttp import web

from core.base.logger import EXTENSION, get_logger
from core.plugin.web_pages import register_route, unregister_route

from ..runtime import use_previous_bot_binding
from ..services import agent as agentmod
from ..services import central
from ..services import config as aiconfig
from ..services import tools as toolmod
from . import external

log = get_logger(EXTENSION, "ai_dev")

STORE_ATTRIBUTE = "_ai_dev_store"
_JOBS_ATTRIBUTE = "_ai_dev_jobs"
_PREFIX = "/api/ext/aidev"
_registered = False
_stream_tasks: set[asyncio.Task] = set()
_JOB_RETENTION_SECONDS = 3600
_MAX_CHAT_BODY_BYTES = 24 * 1024 * 1024
_MAX_MESSAGE_CHARS = 20_000
_MAX_IMAGES = 8
_MAX_IMAGE_CHARS = 4_000_000
_MAX_TOTAL_IMAGE_CHARS = 16_000_000
_MAX_PLUGIN_FILES = 40
_PLUGIN_FILE_ROLES = {"primary", "reference", "test", "protected"}
_IMAGE_DATA_RE = re.compile(
    r"^data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=]+$",
    re.IGNORECASE,
)
_PLUGIN_SOURCE_EXTENSIONS = {
    ".bat",
    ".cfg",
    ".css",
    ".graphql",
    ".htm",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".jsx",
    ".md",
    ".mjs",
    ".py",
    ".pyi",
    ".ps1",
    ".scss",
    ".sh",
    ".sql",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".vue",
    ".xml",
    ".yaml",
    ".yml",
}
_PLUGIN_SOURCE_NAMES = {
    "dockerfile",
    "license",
    "makefile",
    "procfile",
    "requirements.txt",
}
_IGNORED_PLUGIN_PARTS = {
    ".git",
    ".idea",
    ".venv",
    ".vscode",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "venv",
}
_SENSITIVE_PLUGIN_NAME_RE = re.compile(
    r"(?:^\.env(?:\.|$)|(?:^|[._-])(?:credentials?|secrets?|private[_-]?key|api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd)(?:[._-]|$))",
    re.IGNORECASE,
)


def _store():
    """从 Application 实例获取 AIStore 单例 (热重载安全)"""
    from core.application import get_app

    app = get_app()
    return getattr(app, STORE_ATTRIBUTE, None) if app else None


def _jobs() -> dict:
    """任务表挂在 Application 上，避免请求断开丢失任务引用。"""
    from core.application import get_app

    app = get_app()
    if app is None:
        return {}
    jobs = getattr(app, _JOBS_ATTRIBUTE, None)
    if jobs is None:
        jobs = {}
        setattr(app, _JOBS_ATTRIBUTE, jobs)
    now = time.time()
    for sid, job in list(jobs.items()):
        if (
            job.get("status") != "running"
            and now - job.get("finished_at", now) > _JOB_RETENTION_SECONDS
        ):
            jobs.pop(sid, None)
    return jobs


def _job_view(session_id: str) -> dict:
    job = _jobs().get(session_id)
    if not job:
        return {"session_id": session_id, "status": "idle"}
    return {key: value for key, value in job.items() if key != "task"}


def _session_running(session_id: str) -> bool:
    return _job_view(session_id).get("status") == "running"


def register_routes():
    global _registered
    for method, path, handler in _ROUTES:
        register_route(method, _PREFIX + path, use_previous_bot_binding(handler))
    _registered = True
    log.info("AI 开发面板路由已注册: /api/ext/aidev/*")


def unregister_routes():
    global _registered
    _registered = False
    for method, path, _ in _ROUTES:
        unregister_route(method, _PREFIX + path)


async def _get_config(request: web.Request):
    config = aiconfig.public_config()
    config["shared_ai_available"] = central.available()
    config["shared_ai_status"] = central.status()
    config["shared_ai"] = central.public_config()
    return web.json_response({"success": True, "config": config})


async def _set_config(request: web.Request):
    """保存 AI 开发运行参数；接口与密钥始终由中央 AI LLM 管理。"""
    body = await _json(request)
    if not isinstance(body, dict):
        return web.json_response(
            {"success": False, "error": "请求体必须是 JSON 对象"}, status=400
        )
    updates = {}
    for k in (
        "enabled",
        "provider_id",
        "model_preference",
        "temperature",
        "history_limit",
        "tool_timeout",
        "repeat_failure_limit",
        "workflow_enabled",
        "system_prompt",
        "reasoning_effort",
        "chat_system_prompt",
        "central_skills_enabled",
        "central_mcp_enabled",
        "central_agent_enabled",
    ):
        if k in body:
            updates[k] = body[k]
    try:
        aiconfig.set_runtime(updates)
    except (TypeError, ValueError) as error:
        return web.json_response({"success": False, "error": str(error)}, status=400)
    if aiconfig.enabled():
        central.register_capabilities()
    else:
        external.revoke()
        central.unregister_capabilities()
    return await _get_config(request)


async def _get_sessions(request: web.Request):
    sessions = await asyncio.to_thread(_store().list_sessions)
    return web.json_response({"success": True, "sessions": sessions})


async def _create_session(request: web.Request):
    body = await _json(request)
    if not isinstance(body, dict):
        return web.json_response(
            {"success": False, "error": "请求体必须是 JSON 对象"}, status=400
        )
    request_id = str(body.get("request_id", "") or "")[:80]
    sess = await asyncio.to_thread(
        _store().create_session, source="web", request_id=request_id
    )
    return web.json_response(
        {"success": True, "session": {"id": sess["id"], "title": sess.get("title", "")}}
    )


async def _delete_session(request: web.Request):
    body = await _json(request)
    if not isinstance(body, dict):
        return web.json_response(
            {"success": False, "error": "请求体必须是 JSON 对象"}, status=400
        )
    sid = str(body.get("session_id", ""))
    if _session_running(sid):
        return web.json_response(
            {"success": False, "error": "该会话的任务仍在后台运行"}, status=409
        )
    ok = await asyncio.to_thread(_store().delete_session, sid)
    _jobs().pop(sid, None)
    return web.json_response({"success": ok})


async def _get_history(request: web.Request):
    sid = request.query.get("session_id", "")
    store = _store()
    # 三项均为内存快照，在一次事件循环内读取，避免恰好完成时拼出两份回复。
    task = _job_view(sid)
    msgs = store.get_messages(sid)
    events = store.session_events(sid, limit=2000 if task["status"] == "running" else 1000)
    # 仅返回对前端有意义的字段
    view = []
    for m in msgs:
        role = m.get("role")
        if role == "user":
            view.append(
                {"role": "user", "content": _content_text(m.get("content", ""))}
            )
        elif role == "assistant" and m.get("content"):
            view.append(
                {"role": "assistant", "content": _content_text(m.get("content", ""))}
            )
    return web.json_response(
        {"success": True, "messages": view, "events": events, "task": task},
        headers={"Cache-Control": "no-store"},
    )


async def _get_workspace(request: web.Request):
    """返回工作区单层目录结构；不会读取或返回任何文件正文。"""
    path = str(request.query.get("path", ".") or ".").strip()
    if len(path) > 300:
        return web.json_response(
            {"success": False, "error": "工作区路径过长"}, status=400
        )
    try:
        result = await toolmod.run_tool("list_dir", {"path": path})
    except (OSError, TypeError, ValueError) as error:
        return web.json_response({"success": False, "error": str(error)}, status=400)
    entries = []
    for item in result.get("entries", []):
        name = str(item.get("name") or "")
        folded = name.casefold()
        if not name or folded in _IGNORED_PLUGIN_PARTS:
            continue
        if item.get("type") == "file" and _SENSITIVE_PLUGIN_NAME_RE.search(folded):
            continue
        entries.append(
            {
                "name": name,
                "type": "dir" if item.get("type") == "dir" else "file",
                "size": item.get("size"),
            }
        )
    return web.json_response(
        {"success": True, "path": result.get("path", "."), "entries": entries}
    )


def _content_text(content):
    """content 可能是字符串或多模态数组, 统一取出文本部分用于展示。"""
    if isinstance(content, list):
        return "\n".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return content or ""


async def _post_chat(request: web.Request):
    if not _registered or not aiconfig.enabled():
        return web.json_response(
            {"success": False, "retryable": False, "error": "「AI开发与框架管理」已停用"}, status=503
        )
    if request.content_length and request.content_length > _MAX_CHAT_BODY_BYTES:
        return web.json_response({"success": False, "error": "请求体过大"}, status=413)
    body = await _json(request)
    if not isinstance(body, dict):
        return web.json_response(
            {"success": False, "error": "请求体必须是 JSON 对象"}, status=400
        )
    message = str(body.get("message", "")).strip()
    if len(message) > _MAX_MESSAGE_CHARS:
        return web.json_response(
            {"success": False, "error": f"消息不能超过 {_MAX_MESSAGE_CHARS} 个字符"},
            status=400,
        )
    model = str(body.get("model", "") or "").strip()
    provider_id = str(body.get("provider_id") or "").strip() if "provider_id" in body else None
    if provider_id and len(provider_id) > 128:
        return web.json_response({"success": False, "error": "provider_id 过长"}, status=400)
    sid = str(body.get("session_id", "") or "").strip()
    if len(model) > 256 or len(sid) > 128:
        return web.json_response(
            {"success": False, "error": "model 或 session_id 过长"}, status=400
        )
    request_id = str(body.get("request_id", "") or "")[:80]
    mode = (
        "analyze" if str(body.get("mode", "") or "") in {"analyze", "chat"} else "dev"
    )
    try:
        plugin_files = _validate_plugin_files(body.get("plugin_files"))
    except ValueError as error:
        return web.json_response({"success": False, "error": str(error)}, status=400)
    raw_images = body.get("images")
    if raw_images is None:
        raw_images = []
    if not isinstance(raw_images, list) or len(raw_images) > _MAX_IMAGES:
        return web.json_response(
            {"success": False, "error": f"最多上传 {_MAX_IMAGES} 张图片"}, status=400
        )
    images = []
    total_image_chars = 0
    for image in raw_images:
        if not isinstance(image, str) or not _IMAGE_DATA_RE.fullmatch(image):
            return web.json_response(
                {
                    "success": False,
                    "error": "图片必须是 PNG/JPEG/WebP/GIF 的 base64 data URL",
                },
                status=400,
            )
        if len(image) > _MAX_IMAGE_CHARS:
            return web.json_response(
                {"success": False, "error": "单张图片过大"}, status=413
            )
        try:
            encoded = image.split(",", 1)[1]
            decoded_size = len(base64.b64decode(encoded, validate=True))
        except (IndexError, ValueError):
            return web.json_response(
                {"success": False, "error": "图片 base64 内容无效"}, status=400
            )
        if decoded_size > 3 * 1024 * 1024:
            return web.json_response(
                {"success": False, "error": "单张图片解码后不能超过 3MB"}, status=413
            )
        total_image_chars += len(image)
        if total_image_chars > _MAX_TOTAL_IMAGE_CHARS:
            return web.json_response(
                {"success": False, "error": "图片总大小过大"}, status=413
            )
        images.append(image)
    if not message and not images and not plugin_files:
        return web.json_response({"success": False, "error": "消息为空"}, status=400)
    store = _store()
    if sid:
        # 旧标签页可能仍持有已删除的会话。不能改用新的 ID 接受请求，
        # 否则面板轮询旧 ID 得到 idle 后会不断重发。
        sess = store.get_session(sid)
        if sess is None:
            return web.json_response({"success": False, "error": "会话已删除，请新建会话"}, status=404)
    else:
        sess = await asyncio.to_thread(store.create_session, source="web", request_id=request_id)
    if not _registered or not aiconfig.enabled():
        return web.json_response(
            {"success": False, "retryable": False, "error": "「AI开发与框架管理」已停用"}, status=503
        )
    sid = sess["id"]
    current = _jobs().get(sid)
    if current and request_id and current.get("request_id") == request_id:
        return web.json_response(
            {"success": True, "accepted": True, **_job_view(sid)}, status=202
        )
    if current and current.get("status") == "running":
        return web.json_response(
            {
                "success": False,
                "error": "该会话已有任务在后台运行",
                **_job_view(sid),
            },
            status=409,
        )

    job = {
        "session_id": sid,
        "request_id": request_id,
        "status": "running",
        "start_seq": store.event_seq,
        "started_at": time.time(),
        "finished_at": 0,
        "result": None,
    }
    task = asyncio.create_task(
        _run_chat_job(job, store, sid, message, model, images, mode, plugin_files, provider_id),
        name=f"ai-dev-web:{sid}",
    )
    job["task"] = task
    _jobs()[sid] = job
    return web.json_response(
        {"success": True, "accepted": True, **_job_view(sid)}, status=202
    )


async def _run_chat_job(
    job: dict,
    store,
    session_id: str,
    message: str,
    model: str,
    images: list,
    mode: str,
    plugin_files: list,
    provider_id: str | None = None,
):
    """独立于 HTTP 请求执行；手机页面切后台或断线不会取消 Agent。"""
    try:
        result = await agentmod.run_agent(
            store,
            session_id,
            message,
            model,
            images=images,
            mode=mode,
            plugin_files=plugin_files,
            provider_id=provider_id,
        )
        job["result"] = {
            "success": result.get("ok", False),
            "message": result.get("message", ""),
            "reasoning": result.get("reasoning", ""),
            "iterations": result.get("iterations", 0),
            "incomplete": result.get("incomplete", False),
        }
        job["status"] = "completed" if result.get("ok") else "failed"
    except asyncio.CancelledError:
        _mark_cancelled(job, store)
        raise
    except Exception as error:
        log.exception("AI Web 后台任务异常: session=%s", session_id)
        message = f"{type(error).__name__}: {error}"
        store.add_event("error", {"message": message}, session_id)
        job["status"] = "failed"
        job["result"] = {"success": False, "message": message, "iterations": 0}
    finally:
        job["finished_at"] = time.time()


async def _get_task(request: web.Request):
    sid = str(request.query.get("session_id", "") or "")
    job = _job_view(sid)
    if "after" in request.query and "start_seq" in job:
        try:
            after = int(request.query["after"])
        except ValueError:
            return web.json_response({"success": False, "error": "事件序号无效"}, status=400)
        # 只补本次任务的事件。切换会话或开始新任务时不带入之前的调用。
        after = max(after, job["start_seq"])
        job["events"] = [
            event for event in _store().session_events(sid, limit=2000) if event["seq"] > after
        ]
    return web.json_response({"success": True, **job}, headers={"Cache-Control": "no-store"})


def _mark_cancelled(job, store):
    job["status"] = "cancelled"
    job["finished_at"] = time.time()
    job["result"] = {
        "success": False,
        "message": "任务已停止，已执行的操作不会自动撤回。",
        "iterations": 0,
        "incomplete": True,
    }
    store.add_event("info", job["result"], job["session_id"])


async def _stop_task(request: web.Request):
    """只停止面板看到的任务，过期标签页不能误停当前会话的新任务。"""
    body = await _json(request) or {}
    sid = str(body.get("session_id") or "")
    job = _jobs().get(sid)
    if not job or not job["request_id"] or body.get("request_id") != job["request_id"]:
        return web.json_response({"success": False, "error": "任务已变化，请刷新状态"}, status=409)
    if job["status"] == "running":
        task = job["task"]
        if not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if task.cancelled() and job["status"] == "running":
            # 协程首次调度之前就取消时，不会进入 _run_chat_job 的异常处理。
            _mark_cancelled(job, _store())
    return web.json_response({"success": True, **_job_view(sid)})


async def _get_calls(request: web.Request):
    try:
        limit = min(int(request.query.get("limit", 300)), 1000)
    except ValueError:
        limit = 300
    events = await asyncio.to_thread(_store().recent_events, limit)
    return web.json_response({"success": True, "events": events})


async def _clear(request: web.Request):
    body = await _json(request)
    if not isinstance(body, dict):
        return web.json_response(
            {"success": False, "error": "请求体必须是 JSON 对象"}, status=400
        )
    sid = str(body.get("session_id", ""))
    if _session_running(sid):
        return web.json_response(
            {"success": False, "error": "该会话的任务仍在后台运行"}, status=409
        )
    previous = _jobs().get(sid)
    ok = await asyncio.to_thread(_store().clear_session, sid)
    if ok and _jobs().get(sid) is previous:
        _jobs().pop(sid, None)
    return web.json_response({"success": ok})


async def _stream(request: web.Request):
    resp = web.StreamResponse()
    resp.headers["Content-Type"] = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    store = _store()
    q = store.subscribe()
    task = asyncio.current_task()
    if task is not None:
        _stream_tasks.add(task)
    try:
        await resp.prepare(request)
        await resp.write(b'data: {"type":"init"}\n\n')
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=25)
                payload = json.dumps(event, ensure_ascii=False, default=str)
                await resp.write(f"data: {payload}\n\n".encode())
            except TimeoutError:
                await resp.write(b": keepalive\n\n")
    except asyncio.CancelledError:
        if _registered or not resp.prepared:
            raise
    except (ConnectionResetError, RuntimeError):
        pass
    except Exception:
        log.debug("AI 开发事件流连接异常", exc_info=True)
    finally:
        store.unsubscribe(q)
        if task is not None:
            _stream_tasks.discard(task)
    return resp


async def stop_jobs() -> None:
    """停用模块时取消后台任务和现有 SSE 连接。"""
    jobs = _jobs()
    running = [
        job
        for job in jobs.values()
        if job.get("status") == "running" and job.get("task") is not None
    ]
    tasks = [job["task"] for job in running]
    tasks.extend(_stream_tasks)
    for task in tasks:
        if not task.cancelling():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    # 尚未首次调度的任务不会进入 _run_chat_job 的异常处理。
    for job in running:
        if job["status"] == "running" and job["task"].cancelled():
            _mark_cancelled(job, _store())
    jobs.clear()


async def _json(request: web.Request) -> dict | None:
    try:
        value = await request.json()
        return value if isinstance(value, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _validate_plugin_files(raw_files) -> list[dict]:
    """校验工作区路径引用；请求中禁止携带源码正文。"""
    if raw_files is None:
        return []
    if not isinstance(raw_files, list):
        raise ValueError("plugin_files 必须是数组")
    if len(raw_files) > _MAX_PLUGIN_FILES:
        raise ValueError(f"最多选择 {_MAX_PLUGIN_FILES} 个插件文件")

    files = []
    seen_paths = set()
    for item in raw_files:
        if not isinstance(item, dict):
            raise ValueError("插件文件数据格式无效")
        raw_path = item.get("path")
        if "content" in item:
            raise ValueError("插件路径引用不得包含源码正文 content")
        if not isinstance(raw_path, str):
            raise ValueError("插件路径引用必须包含文本 path")

        kind = str(item.get("kind") or "file").strip().casefold()
        if kind not in {"file", "directory"}:
            raise ValueError("插件路径 kind 仅支持 file 或 directory")
        role = str(item.get("role") or "primary").strip().casefold()
        if role not in _PLUGIN_FILE_ROLES:
            raise ValueError(
                "插件目标 role 仅支持 primary、reference、test 或 protected"
            )

        path = raw_path.strip().replace("\\", "/").strip("/")
        parts = path.split("/")
        if (
            not path
            or len(path) > 300
            or any(not part or part in {".", ".."} for part in parts)
            or any(ord(char) < 32 for char in path)
            or re.match(r"^[A-Za-z]:", path)
        ):
            raise ValueError("插件文件路径无效")
        folded_parts = {part.casefold() for part in parts}
        if folded_parts & _IGNORED_PLUGIN_PARTS:
            raise ValueError(f"不支持选择构建或缓存目录中的文件: {path}")

        name = parts[-1]
        folded_name = name.casefold()
        if kind == "file":
            extension = (
                "." + folded_name.rsplit(".", 1)[-1] if "." in folded_name else ""
            )
            if (
                extension not in _PLUGIN_SOURCE_EXTENSIONS
                and folded_name not in _PLUGIN_SOURCE_NAMES
            ):
                raise ValueError(f"不支持的插件文件类型: {path}")
            if _SENSITIVE_PLUGIN_NAME_RE.search(folded_name):
                raise ValueError(f"为避免泄露凭据，不能选择敏感文件: {path}")

        normalized_key = path.casefold()
        if normalized_key in seen_paths:
            continue
        seen_paths.add(normalized_key)
        files.append(
            {
                "path": path,
                "kind": kind,
                "role": role,
                "source": "workspace",
            }
        )
    return files


_ROUTES = (
    ("GET", "/config", _get_config),
    ("POST", "/config", _set_config),
    ("GET", "/sessions", _get_sessions),
    ("POST", "/sessions", _create_session),
    ("POST", "/sessions/delete", _delete_session),
    ("GET", "/history", _get_history),
    ("GET", "/workspace", _get_workspace),
    ("POST", "/chat", _post_chat),
    ("GET", "/task", _get_task),
    ("POST", "/task/stop", _stop_task),
    ("GET", "/calls", _get_calls),
    ("POST", "/clear", _clear),
    ("GET", "/stream", _stream),
)
