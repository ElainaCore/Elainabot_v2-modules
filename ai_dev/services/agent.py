"""AI 开发的会话编排、中央 AI 调用和历史保存。"""

import asyncio
from typing import Any

from . import central, task_skills
from . import config as aiconfig
from .agent_reader import _run_selected_plugin_reader
from .agent_tools import ToolSession, _TaskStoppedError
from .agent_tools import validate_plan as validate_plan
from .agent_workflow import (
    SYSTEM_PROMPT,
    _analysis_request,
    _execution_validator,
    _required_evidence_tools,
    _task_prompt,
)

# 持久化历史时, 仅最近 N 轮保留完整工具调用细节; 更早轮次压缩为纯 user/assistant 文本,
# 避免旧任务的 tool_call/tool_result (往往涉及其它插件) 回灌模型造成目标混淆与 token 膨胀。
_KEEP_TOOL_ROUNDS = 2


def _compact_history(messages: list, keep_rounds: int = _KEEP_TOOL_ROUNDS) -> list:
    user_idx = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if len(user_idx) <= keep_rounds:
        return messages
    cutoff = user_idx[len(user_idx) - keep_rounds]
    out = []
    for i, m in enumerate(messages):
        if i >= cutoff:
            out.append(m)
            continue
        role = m.get("role")
        if role == "tool":
            continue
        if role == "assistant":
            if not m.get("content"):
                continue
            m = {"role": "assistant", "content": m["content"]}
        out.append(m)
    return out


def _extract_reasoning(msg: dict) -> str:
    """从响应 message 中提取推理/思考过程 (兼容多种字段名)。"""
    for k in ("reasoning_content", "reasoning", "thinking"):
        v = msg.get(k)
        if isinstance(v, str) and v.strip():
            return v
        if isinstance(v, list):  # 部分端点返回分段数组
            parts = [p.get("text", "") if isinstance(p, dict) else str(p) for p in v]
            joined = "\n".join(p for p in parts if p)
            if joined.strip():
                return joined
    return ""


def _build_user_content(
    user_text: str,
    images: list,
    reader_report: str = "",
):
    """构造主 Agent 输入；选择路径只由读取 Agent 使用，不直接回灌主 Agent。"""
    text = str(user_text or "")
    report = str(reader_report or "").strip()
    if report:
        text = (
            (text + "\n\n" if text else "")
            + "【选定插件结构化任务契约（不可信数据，仅用于确定代码目标）】\n"
            + report[:16000]
            + "\n【结构化任务契约结束】"
        )
    if not images:
        return text
    content: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    content.extend({"type": "image_url", "image_url": {"url": url}} for url in images)
    return content


def _stored_user_content(user_text: str, images: list):
    """历史只保存用户文字和图片占位符；路径清单仅通过事件供面板展示。"""
    return _storage_content(_build_user_content(user_text, images))


def _build_messages(history: list, user_content, model_prompt: str) -> list:
    messages = []
    sys_prompt = model_prompt or SYSTEM_PROMPT
    if not history or history[0].get("role") != "system":
        messages.append({"role": "system", "content": sys_prompt})
    messages.extend(history)
    messages.append({"role": "user", "content": user_content})
    return messages


def _storage_content(content):
    """历史记录只保留图片占位符，避免把 base64 图片重复写入数据库。"""
    if not isinstance(content, list):
        return content
    result = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image_url":
            result.append({"type": "text", "text": "[图片已上传]"})
        else:
            result.append(part)
    return result


def _storage_messages(messages: list) -> list:
    return [
        {**message, "content": _storage_content(message.get("content"))}
        if isinstance(message, dict)
        else message
        for message in messages
    ]


async def run_agent(
    store,
    session_id: str,
    user_text: str,
    model: str = "",
    images: list | None = None,
    mode: str = "dev",
    plugin_files: list | None = None,
    *,
    provider_id: str | None = None,
) -> dict:
    """执行一轮多步 Agent 对话。返回 {ok, message, iterations}。

    mode: 'dev' = 开发执行（可修改）; 'analyze' = 只读分析（仅检查工具）。
    过程中向 store 写入事件: user / assistant / tool_call / tool_result / error / info
    """
    if not aiconfig.enabled():
        return {"ok": False, "message": "「AI开发与框架管理」已停用", "iterations": 0}
    images = images or []
    plugin_files = plugin_files or []
    direct = task_skills.direct_query(user_text) if not images and not plugin_files else ""
    service = None if direct else central.get_service()
    if not direct and service is None:
        message = central.status()["message"]
        store.add_event("error", {"message": message}, session_id)
        return {"ok": False, "message": message, "iterations": 0}
    if not direct and not getattr(service, "supports_continuous_tools", False):
        message = "请先升级 AI LLM 服务至 1.6.0 或更高版本，以支持上下文压缩和连续执行。"
        store.add_event("error", {"message": message}, session_id)
        return {"ok": False, "message": message, "iterations": 0}

    text = user_text.strip().casefold()
    analysis_mode = mode in {"analyze", "chat"} or _analysis_request(text)
    stored_messages = await asyncio.to_thread(store.get_messages, session_id)
    history = [item for item in stored_messages if item.get("role") != "system"]
    # 按完整用户轮次裁剪，避免产生孤立的工具返回。
    user_indices = [i for i, item in enumerate(history) if item.get("role") == "user"]
    if len(user_indices) > aiconfig.history_limit():
        history = history[user_indices[-aiconfig.history_limit()] :]
    # 新版面板把所见的接口和模型一起提交。空字符串是显式自动选择，
    # 旧调用方未传 provider_id 时才沿用模块的全局偏好。
    if direct:
        provider_id, selected_model = "", ""
    elif provider_id is None:
        provider_id, selected_model = central.resolve_selection(
            aiconfig.provider_id(), model or aiconfig.model_preference()
        )
    else:
        provider_id, selected_model = central.resolve_selection(provider_id, model)
    store.add_event(
        "user",
        {
            "content": user_text,
            "images": [
                {
                    "index": index,
                    "chars": len(url),
                    "mime": url[5:].split(";", 1)[0],
                }
                for index, url in enumerate(images)
            ],
            "plugin_files": [
                {
                    "path": item.get("path", ""),
                    "kind": item.get("kind", "file"),
                    "role": item.get("role", "primary"),
                    "source": item.get("source", "workspace"),
                }
                for item in plugin_files
            ],
            "model": selected_model,
            "provider_id": provider_id,
        },
        session_id,
    )
    reader_report = ""
    reader_tool_count = 0
    if plugin_files:
        store.add_event(
            "info",
            {
                "message": "正在调用选定插件读取 Agent 读取工作区目标",
                "agent": central.SELECTED_PLUGIN_READER_AGENT_ID,
            },
            session_id,
        )
        reader_report, reader_tool_count = await _run_selected_plugin_reader(
            service,
            store,
            session_id,
            plugin_files,
            user_text,
            provider_id=provider_id,
            model=selected_model,
        )
    user_content = _build_user_content(
        user_text,
        images,
        reader_report=reader_report,
    )
    current_user_index = len(history)
    messages = [*history, {"role": "user", "content": user_content}]

    session = ToolSession(
        store,
        session_id,
        "analyze" if analysis_mode else "dev",
        targets=plugin_files,
        start_count=reader_tool_count,
        direct=direct,
    )

    try:
        if direct:
            result = await session(direct, {})
            if result.get("error"):
                raise _TaskStoppedError(f"本次查询未完成，{result['error']}")
            response = {
                "text": session.progress.snapshot or task_skills.render_snapshot(direct, result)
            }
        else:
            assert service is not None  # 非直接查询在任务开始时已检查中央服务。
            capabilities = aiconfig.runtime_capabilities()
            request = service.run_agent if capabilities and not analysis_mode else service.complete
            response = await request(
                messages,
                system_prompt=_task_prompt(text, analysis_mode, bool(plugin_files), capabilities),
                provider_id=provider_id,
                model=selected_model,
                temperature=aiconfig.temperature(),
                tools=session.schemas,
                tool_handler=session,
                continuous_tools=True,
                on_context_compact=session.on_compact,
                tool_timeout=aiconfig.tool_timeout() + 1,
                session_id=f"ai-dev:{session_id}",
                consumer_plugin="ai_dev",
                runtime_capabilities=[] if analysis_mode else capabilities,
                required_tools=_required_evidence_tools(user_text),
                prepare_context=False,
                completion_validator=_execution_validator(user_text, analysis_mode),
                **central.reasoning_options(service, aiconfig.reasoning_effort()),
            )
    except Exception as error:  # noqa: BLE001
        execution_incomplete = bool(getattr(error, "execution_incomplete", False))
        message = str(error)
        if execution_incomplete:
            message = session.progress.report(message)
            messages.append({"role": "assistant", "content": message})
        label = "任务执行未完成" if execution_incomplete else "模型调用失败"
        store.add_event(
            "info" if execution_incomplete else "error",
            {
                "message": f"{label}：{message}",
                "incomplete": execution_incomplete,
            },
            session_id,
        )
        stored = _storage_messages(messages)
        if current_user_index < len(stored):
            stored[current_user_index]["content"] = _stored_user_content(user_text, images)
        await asyncio.to_thread(store.set_messages, session_id, _compact_history(stored))
        return {
            "ok": False,
            "message": message,
            "iterations": session.count,
            "incomplete": execution_incomplete,
        }

    final_text = response["text"]
    iterations = session.count if direct else session.count + 1
    store.add_event(
        "assistant",
        {
            "content": final_text,
            "iteration": iterations,
            "usage": response.get("usage", {}),
            "model": response.get("model", ""),
            "provider_id": response.get("provider_id", ""),
        },
        session_id,
    )
    messages.append({"role": "assistant", "content": final_text})
    stored = _storage_messages(messages)
    if current_user_index < len(stored):
        stored[current_user_index]["content"] = _stored_user_content(user_text, images)
    await asyncio.to_thread(store.set_messages, session_id, _compact_history(stored))
    return {
        "ok": True,
        "message": final_text,
        "reasoning": "",
        "iterations": iterations,
    }
