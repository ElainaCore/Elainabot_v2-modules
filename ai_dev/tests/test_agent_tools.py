"""内置工具和中央 AI 接入的离线回归测试。"""

import asyncio
import inspect
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from ai_dev.services import agent, central, config, tools
from ai_dev.services.agent_tools import ToolSession
from ai_dev.services.tool_catalog import Tool, ToolCatalog


def names(schemas):
    return [item["function"]["name"] for item in schemas]


class CatalogTests(unittest.TestCase):
    def test_existing_roles_and_handlers(self):
        ordered = [
            "search_code",
            "check_python",
            "list_dir",
            "read_file",
            "read_ranges",
            "code_outline",
            "inspect_plugin",
            "find_references",
            "write_file",
            "edit_file",
            "delete_file",
            "list_plugins",
            "list_handlers",
            "reload_plugin",
            "test_command",
            "get_config",
            "set_config",
            "system_info",
            "git_status",
            "git_diff",
            "send_qq_message",
            "run_tests",
            "verify_change",
            "update_plan",
            "batch_read",
        ]
        reader = [
            "search_code",
            "list_dir",
            "read_file",
            "read_ranges",
            "code_outline",
            "inspect_plugin",
            "find_references",
            "list_plugins",
        ]
        review = [
            "search_code",
            "check_python",
            "read_file",
            "read_ranges",
            "code_outline",
            "find_references",
            "git_status",
            "git_diff",
        ]
        analyze = set(
            reader
            + review
            + ["list_handlers", "get_config", "system_info", "update_plan", "batch_read"]
        )
        self.assertEqual(names(tools.TOOLS_SCHEMA), ordered)
        self.assertEqual(names(tools.schemas_for_mode("dev")), ordered)
        self.assertEqual(names(tools.schemas_for_mode("reader")), reader)
        self.assertEqual(names(tools.schemas_for_mode("review")), review)
        for mode in ("analyze", "chat", "other"):
            self.assertEqual(
                names(tools.schemas_for_mode(mode)), [n for n in ordered if n in analyze]
            )
        self.assertEqual(tools.catalog.batch_names(), analyze - {"batch_read", "update_plan"})
        self.assertEqual(set(tools.catalog.handlers), set(ordered) - {"update_plan"})
        for spec in tools.TOOLS_SCHEMA:
            data = spec["function"]
            if data["name"] == "update_plan":
                continue
            handler = tools.catalog.handlers[data["name"]]
            self.assertEqual(
                set(inspect.signature(handler).parameters), set(data["parameters"]["properties"])
            )

    def test_one_declaration_is_enough_for_an_extension(self):
        read = Tool("lookup", AsyncMock(), "查询示例", {"type": "object"}, modes=("analyze",))
        catalog = ToolCatalog([read])
        self.assertEqual(names(catalog.for_mode("analyze")), ["lookup"])
        self.assertEqual(catalog.for_mode("reader"), [])
        self.assertEqual(catalog.batch_names(), {"lookup"})
        self.assertIs(catalog.handlers["lookup"], read.handler)
        with self.assertRaisesRegex(ValueError, "重复"):
            ToolCatalog([read, read])
        with self.assertRaisesRegex(ValueError, "写入"):
            ToolCatalog(
                [Tool("change", AsyncMock(), "修改示例", {}, modes=("review",), change="path")]
            )

    def test_completion_uses_actual_outcomes(self):
        validator = agent._execution_validator("修改插件命令", False)
        events = [
            {"name": "batch_read", "result": {"results": [{"name": "read_file", "result": {}}]}},
            {"name": "edit_file", "arguments": {"path": "plugin.py"}, "result": {"ok": True}},
            {
                "name": "verify_change",
                "result": {
                    "success": False,
                    "steps": [
                        {"step": "check_python", "ok": True, "result": {"ok": True}},
                        {"step": "reload_plugin", "ok": True, "result": {"loaded": True}},
                    ],
                },
            },
            {"name": "test_command", "result": {"matched": True, "timed_out": True}},
        ]
        self.assertIn("触发", validator("", events))
        events[-1]["result"]["timed_out"] = False
        self.assertIsNone(validator("", events))
        self.assertIsNone(agent._execution_validator("修改插件命令", True))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Mock()
        self.store.get_messages.return_value = []
        for stub in (
            patch.object(config, "_override_cache", {}),
            patch.object(config, "cfg", SimpleNamespace(get=lambda *_: None)),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    async def test_batch_order_and_scoping(self):
        read = AsyncMock(side_effect=[{"content": "ok"}, ValueError("gone")])
        with patch.dict(tools.catalog.handlers, read_file=read):
            calls = [{"name": "read_file", "arguments": {"path": path}} for path in ("a", "b")]
            rows = (await tools.run_tool("batch_read", {"calls": calls}))["results"]
            self.assertEqual(rows[0]["result"], {"content": "ok"})
            self.assertEqual(rows[1]["error"], "gone")
            with self.assertRaisesRegex(ValueError, "只读"):
                await tools.run_tool("batch_read", {"calls": [calls[0], {"name": "write_file"}]})
            self.assertEqual(read.await_count, 2)

    async def test_read_reuse_compaction_and_changes(self):
        session = ToolSession(
            self.store, "s", "dev", targets=[{"path": "ref", "role": "reference"}]
        )
        with patch.object(tools, "run_tool", AsyncMock(return_value={"ok": True})) as run:
            read = {"path": "a.py"}
            await session("read_file", read)
            await session("check_python", read)
            self.assertTrue((await session("read_file", read))["skipped"])
            session.on_compact({"before": 50, "after": 20})
            await session("read_file", read)
            self.assertTrue((await session("check_python", read))["skipped"])
            self.assertTrue((await session("edit_file", {"path": "ref"}))["protected"])
            self.assertEqual(run.await_count, 3)
            await session("write_file", read)
            await session("check_python", read)
            self.assertEqual(run.await_count, 5)
            self.assertEqual(session.count, 6)
            self.assertEqual(session.progress.verified, ["check_python"])

    async def test_direct_query_and_plan(self):
        with (
            patch.object(central, "get_service") as service,
            patch.object(tools, "run_tool", AsyncMock(return_value={"plugins": []})),
        ):
            result = await agent.run_agent(self.store, "s", "列出所有插件")
            self.assertTrue(result["ok"])
            self.assertEqual(result["iterations"], 1)
            service.assert_not_called()
        session = ToolSession(self.store, "s", "dev")
        args = {"steps": [{"step": "核对配置", "status": "in_progress"}]}
        self.assertEqual(await session("update_plan", args), agent.validate_plan(args))
        info = self.store.add_event.call_args_list[-2].args
        self.assertEqual(info[0], "info")
        self.assertEqual(info[1]["plan"]["steps"], args["steps"])

    async def test_timeout_is_reported_and_cancellation_propagates(self):
        session = ToolSession(self.store, "s", "analyze")
        with (
            patch.object(config, "tool_timeout", return_value=0),
            patch.object(tools, "run_tool", AsyncMock()),
        ):
            result = await session("list_dir", {})
        self.assertIn("TimeoutError", result["error"])
        self.assertFalse(self.store.add_event.call_args.args[1]["ok"])
        with (
            patch.object(tools, "run_tool", AsyncMock(side_effect=asyncio.CancelledError)),
            self.assertRaises(asyncio.CancelledError),
        ):
            await session("list_dir", {})

    async def test_missing_reader_result_preserves_the_selected_target(self):
        service = SimpleNamespace(complete=AsyncMock(side_effect=RuntimeError("offline")))
        contract, count = await agent._run_selected_plugin_reader(
            service, self.store, "s", [{"path": "demo.py", "role": "reference"}], "确认接口", "", ""
        )
        self.assertEqual(count, 0)
        target = json.loads(contract)["targets"][0]
        self.assertEqual(
            (target["path"], target["role"], target["status"]), ("demo.py", "reference", "missing")
        )
        self.assertIn("offline", target["reason"])

    async def test_reader_and_main_share_the_runner_but_not_progress(self):
        async def reader(messages, **options):
            self.assertFalse(options["include_plugin_tools"])
            with self.assertRaisesRegex(ValueError, "读取 Agent"):
                await options["tool_handler"]("get_config", {})
            await options["tool_handler"]("read_file", {"path": "demo.py"})
            return {"text": '{"summary":"demo contract"}'}

        async def main(messages, **options):
            self.assertIn("demo contract", messages[-1]["content"])
            self.assertEqual(options["provider_id"], "demo")
            self.assertEqual(options["model"], "small")
            self.assertEqual(options["reasoning_effort"], "low")
            result = await options["tool_handler"]("read_file", {"path": "demo.py"})
            self.assertEqual(result, {"ok": True})
            return {"text": "done"}

        service = SimpleNamespace(supports_continuous_tools=True, complete=reader, run_agent=main)
        with (
            patch.object(central, "get_service", return_value=service),
            patch.object(central, "resolve_selection", return_value=("demo", "small")),
            patch.object(config, "reasoning_effort", return_value="low"),
            patch.object(tools, "run_tool", AsyncMock(return_value={"ok": True})),
        ):
            result = await agent.run_agent(
                self.store, "s", "修改代码", plugin_files=[{"path": "demo.py"}]
            )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["iterations"], 3)
        calls = [c.args[1] for c in self.store.add_event.call_args_list if c.args[0] == "tool_call"]
        self.assertEqual([c["iteration"] for c in calls], [1, 2])
        self.assertEqual(calls[0]["agent"], central.SELECTED_PLUGIN_READER_AGENT_ID)
        self.assertNotIn("agent", calls[1])
        self.assertNotIn("demo contract", str(self.store.set_messages.call_args))
