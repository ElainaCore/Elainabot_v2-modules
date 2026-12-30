"""独立进程中的插件试运行。临时配置和模拟发送器用于功能测试，不提供系统级沙箱。"""

import asyncio
import json
import sys
from pathlib import Path


def check_sources(folder):
    # 让过大或过深的语法树只影响本次子进程。静态检查不导入框架或插件。
    for path in folder.rglob("*.py"):
        relative = path.relative_to(folder).as_posix()
        try:
            compile(path.read_bytes(), relative, "exec", dont_inherit=True)
        except SyntaxError as exc:
            raise ValueError(
                f"{relative} 第 {exc.lineno} 行，第 {exc.offset} 列：{exc.msg}"
            ) from None


class CaptureSender:
    def __init__(self):
        self.replies = []

    def __getattr__(self, action):
        async def capture(*args, **kwargs):
            if not action.startswith(("reply", "send_to_")):
                raise RuntimeError(f"测试发送器未模拟 {action}")
            values = [str(value)[:1000] for value in args if isinstance(value, str)]
            text = kwargs.get(
                "content", kwargs.get("text", values[-1] if values else "")
            )
            if len(self.replies) >= 12:
                raise RuntimeError("单次测试回复超过 12 条")
            reply = {"action": action, "text": str(text)[:1000]}
            if kwargs.get("template_name"):
                reply["template"] = str(kwargs["template_name"])[:100]
            self.replies.append(reply)
            result = {"msg_id": f"test-{len(self.replies)}"}
            if action.startswith("send_to_"):
                return (
                    (True, result)
                    if action == "send_to_channel"
                    else (True, result, {})
                )
            return result

        return capture


async def run(name, cases):
    from core.base.config import cfg
    from core.message.event import Event
    from core.plugin import _dispatch, _loader
    from core.plugin.manager import PluginManager
    from core.plugin.web_pages import get_routes

    config = Path("config")
    config.mkdir()
    bot = {
        "appid": "test",
        "owner_ids": ["owner"],
        "message": {"send_default_response": False},
    }
    (config / "bot.yaml").write_text(json.dumps({"bots": [bot]}), encoding="utf-8")
    cfg.init(config)

    class TrialManager(PluginManager):
        async def _exec_handler(self, handler, *args, **kwargs):
            executed.append(str(handler["name"])[:100])
            await super()._exec_handler(handler, *args, **kwargs)

    executed = []
    manager = TrialManager("plugins")
    errors = []

    # 分发器会捕获处理器异常并记日志，需要将这些错误纳入断言结果。
    def record_error(_source, _name, error, **kwargs):
        if len(errors) < 10:
            errors.append(f"{type(error).__name__}: {error}"[:400])

    _dispatch.report_error = _loader.report_error = record_error
    results = []
    try:
        if not await manager.reload(name, strict=True):
            raise RuntimeError("临时插件未加载")
        handlers = manager.get_command_list()
        routes = [r for r in get_routes() if r["owner"] == name][:100]
        for index, case in enumerate(cases):
            user = "owner" if case.get("as_owner") else "guest"
            group = case.get("scene") == "group"
            data = {
                "id": f"trial-{index}",
                "content": case["text"],
                "author": {"id": user, "user_openid": user, "member_openid": user},
            }
            if group:
                data["group_openid"] = "trial-group"
            kind = "GROUP_AT_MESSAGE_CREATE" if group else "C2C_MESSAGE_CREATE"
            event = Event.from_websocket("test", {"t": kind, "d": data})
            sender = CaptureSender()
            before = len(errors)
            # 权限不足时框架也会返回已处理，但实际并没有执行插件指令。
            executed.clear()
            handled = await manager.dispatch(event, sender, wait_handlers=True)
            matched = bool(executed)
            expected = case.get("reply_contains")
            passed = (
                len(errors) == before
                and matched == case.get("expect_match", True)
                and (not expected or any(expected in r["text"] for r in sender.replies))
            )
            results.append(
                {
                    "case": index + 1,
                    "matched": matched,
                    "handlers": executed[:100],
                    "handled": handled,
                    "replies": sender.replies,
                    "passed": passed,
                    "errors": errors[before:],
                }
            )
    finally:
        await manager.unload(name)
    return {
        "passed": not errors and all(r["passed"] for r in results),
        "handlers": [str(h["name"])[:100] for h in handlers[:100]],
        "cases": results,
        "routes": routes,
        "errors": errors,
    }


if __name__ == "__main__":
    output = Path("result.json").absolute()
    result: dict[str, object]
    try:
        cases = json.loads(Path("cases.json").read_text(encoding="utf-8"))
        check_sources(Path("plugins") / sys.argv[2])
        if cases is None:
            result = {"passed": True}
        else:
            sys.path.insert(0, sys.argv[1])
            result = asyncio.run(run(sys.argv[2], cases))
    except Exception as exc:
        result = {"passed": False, "errors": [f"{type(exc).__name__}: {exc}"[:500]]}
    output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
