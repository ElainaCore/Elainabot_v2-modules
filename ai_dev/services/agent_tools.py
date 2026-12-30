"""一次 Agent 请求内的执行进度、工具调用与面板事件。"""

import asyncio
import hashlib
import json
import posixpath
import time
import uuid

from . import central, task_skills
from . import config as aiconfig
from . import tools as toolmod


def validate_plan(arguments: dict) -> dict:
    steps = arguments.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
        raise ValueError("计划需要 1 到 12 个步骤")
    normalized = []
    for item in steps:
        if not isinstance(item, dict) or item.get("status") not in {
            "pending",
            "in_progress",
            "completed",
        }:
            raise ValueError("计划步骤状态无效")
        text = item.get("step")
        if not isinstance(text, str) or not text.strip() or len(text) > 300:
            raise ValueError("步骤描述需要 1 到 300 个字符")
        normalized.append({"step": text.strip(), "status": item["status"]})
    if sum(item["status"] == "in_progress" for item in normalized) > 1:
        raise ValueError("同时只能有一个进行中的步骤")
    return {"steps": normalized, "explanation": str(arguments.get("explanation", ""))[:1000]}


def _selected_target_write_error(name: str, arguments: dict, plugin_files: list) -> str:
    """对 reference/protected 路径实施工具层写保护。"""
    tool = toolmod.catalog.tools.get(name)
    if not tool or tool.change != "path" or not isinstance(arguments, dict):
        return ""
    path = (
        posixpath.normpath(str(arguments.get("path") or "").replace(chr(92), "/"))
        .strip("/")
        .casefold()
    )
    if not path:
        return ""
    for item in plugin_files:
        role = str(item.get("role") or "primary").casefold()
        if role not in {"reference", "protected"}:
            continue
        target = (
            posixpath.normpath(str(item.get("path") or "").replace(chr(92), "/"))
            .strip("/")
            .casefold()
        )
        if path == target or (item.get("kind") == "directory" and path.startswith(target + "/")):
            label = "只读参考" if role == "reference" else "禁止修改"
            return f"目标 {item.get('path')} 的角色是{label}，拒绝写入"
    return ""


class _TaskStoppedError(RuntimeError):
    execution_incomplete = True


class _TurnProgress:
    """只在一次请求内跟踪执行证据。不缓存文件正文、测试输出或敏感参数。"""

    def __init__(self):
        self.seen = {}
        self.failures = {}
        self.repeats = 0
        self.changes = []
        self.verified = []
        self.last_failure = ""
        self.snapshot = ""

    def forget_reads(self):
        self.seen = {
            key: entry
            for key, entry in self.seen.items()
            if toolmod.catalog.tools[entry[1]].verification
        }

    def before(self, name: str, arguments: dict) -> tuple[bytes, dict | None]:
        key = hashlib.sha256(
            json.dumps([name, arguments], sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).digest()
        reason = ""
        if key in self.seen:
            reason = f"{name} 已在第 {self.seen[key][0]} 次调用成功，请使用已有结果。"
        elif self.failures.get(key, 0) >= aiconfig.repeat_failure_limit():
            reason = f"{name} 相同参数失败已达上限，请改正参数或汇报阻塞原因。"
        if reason:
            self.repeats += 1
            if self.repeats >= 3:
                raise _TaskStoppedError("连续请求已完成或已达失败上限的操作，已停止重复执行。")
            return key, {"ok": False, "skipped": True, "error": reason}
        return key, None

    def record(self, key, name, result, ok, index):
        self.repeats = 0
        if not ok:
            # 文件可能被其他编辑器改动，允许读取新版本及其校验值。
            if name == "edit_file":
                self.seen.clear()
            self.failures[key] = self.failures.get(key, 0) + 1
            self.last_failure = name
            return
        self.failures.pop(key, None)
        if name == self.last_failure:
            self.last_failure = ""
        tool = toolmod.catalog.tools.get(name)
        if tool and tool.change:
            self.seen.clear()
            self.failures.clear()
            self.verified.clear()
            self.snapshot = ""
            self.changes.append(str(result.get("path") or name))
        if tool and tool.reusable and isinstance(result, dict) and not result.get("truncated"):
            self.seen[key] = (index, name)
        if tool and tool.verification:
            self.verified.append(name)
        if (
            name == "system_info"
            and isinstance(result, dict)
            and "os" in result
            and "python" in result
        ):
            self.snapshot = task_skills.render_snapshot(name, result)

    def report(self, reason):
        parts = [reason]
        if self.changes:
            parts.append("已执行变更：" + "、".join(dict.fromkeys(self.changes)))
        if self.verified:
            parts.append("已通过的验证工具：" + "、".join(dict.fromkeys(self.verified)))
        if self.last_failure:
            parts.append(f"最近未通过的步骤是 {self.last_failure}，请查看对应工具结果。")
        if self.snapshot:
            parts.append(self.snapshot)
        return "\n".join(parts)


class ToolSession:
    """一轮请求独享的工具执行器，供主 Agent、选定文件读取和直接查询共用。"""

    def __init__(
        self,
        store,
        session_id: str,
        mode: str,
        *,
        targets=(),
        start_count: int = 0,
        direct: str = "",
    ):
        self.store = store
        self.session_id = session_id
        self.targets = targets
        self.count = start_count
        self.progress = _TurnProgress()
        self.schemas = [] if direct else toolmod.schemas_for_mode(mode)
        self.allowed = {direct} if direct else {item["function"]["name"] for item in self.schemas}
        self.reader = mode == "reader"

    def on_compact(self, stats: dict):
        # 离开上下文的源码允许按需再读，验证和写入证据继续保留。
        self.progress.forget_reads()
        self.store.add_event(
            "info",
            {
                "message": f"已自动压缩上下文（约 {stats['before']} → {stats['after']} tokens），继续执行。",
                "context_compaction": stats,
            },
            self.session_id,
        )

    def _event(self, kind: str, data: dict):
        if self.reader:
            data["agent"] = central.SELECTED_PLUGIN_READER_AGENT_ID
        self.store.add_event(kind, data, self.session_id)

    async def _execute(self, name: str, arguments: dict) -> dict:
        if name not in self.allowed:
            raise ValueError(f"当前模式不允许工具: {name}")
        protection_error = _selected_target_write_error(name, arguments, self.targets)
        if protection_error:
            return {"error": protection_error, "protected": True}
        if name == "update_plan":
            plan = validate_plan(arguments)
            summary = "；".join(f"[{step['status']}] {step['step']}" for step in plan["steps"])
            self._event("info", {"message": "任务计划：" + summary, "plan": plan})
            return plan
        return await asyncio.wait_for(
            toolmod.run_tool(name, arguments), timeout=aiconfig.tool_timeout()
        )

    async def __call__(self, name: str, arguments: dict) -> dict:
        # 读取 Agent 遇到范围外的工具时由上层决定如何降级，不计入已执行次数。
        if self.reader and name not in self.allowed:
            raise ValueError(f"读取 Agent 不允许调用工具: {name}")
        fingerprint, skipped = self.progress.before(name, arguments)
        if skipped:
            return skipped
        self.count += 1
        call_id = uuid.uuid4().hex[:16]
        self._event(
            "tool_call",
            {
                "id": call_id,
                "name": name,
                "arguments": arguments,
                "iteration": self.count,
            },
        )
        started = time.monotonic()

        def finish(result, ok):
            self._event(
                "tool_result",
                {
                    "id": call_id,
                    "name": name,
                    "ok": ok,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "result": result,
                },
            )

        try:
            result = await self._execute(name, arguments)
            ok = toolmod.catalog.succeeded({"name": name, "result": result})
        except asyncio.CancelledError:
            # 取消必须向上层传递，同时为面板的调用时间线补齐终态。
            finish({"cancelled": True, "error": "已停止等待工具结果，已执行的操作不会自动撤回。"}, False)
            raise
        except Exception as error:  # noqa: BLE001
            result = {"error": f"{type(error).__name__}: {error}"}
            ok = False
        self.progress.record(fingerprint, name, result, ok, self.count)
        finish(result, ok)
        return result
