import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from core import application
from core.base.config import cfg
from core.bot.registry import BotRegistry
from core.module.manager import ModuleManager
from core.plugin.bot_scope import plugin_bot_scope
from core.plugin.decorators import _pending_handlers
from core.plugin.manager import PluginManager
from core.plugin.web_pages import get_pages, match_route
from web import auth
from web.api import handle_ext_route


class ModuleLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_module_lifecycle_imports_settings_and_excludes_legacy_history(self):
        await self._check_legacy_upgrade("ai_dev")

    async def test_market_plugin_upgrade_preserves_settings_and_bot_scope(self):
        await self._check_legacy_upgrade("AI开发插件")

    async def _check_legacy_upgrade(self, legacy_name):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        name = "ai_dev_lifecycle_fixture"
        module_dir = root / "modules" / name
        shutil.copytree(
            Path(__file__).resolve().parents[1],
            module_dir,
            ignore=shutil.ignore_patterns("__pycache__", "data", "tests"),
        )
        legacy = root / "plugins" / legacy_name
        (legacy / "data").mkdir(parents=True)
        (legacy / "main.py").write_text("# Previous plugin entry\n", encoding="utf-8")
        files = {
            "sessions.json": json.dumps(
                {"legacy_id": {"id": "legacy_id", "title": "旧任务", "messages": []}},
                ensure_ascii=False,
            ),
            "events.jsonl": json.dumps(
                {"seq": 1, "type": "info", "session_id": "legacy_id", "data": {}}
            )
            + "\n",
            "runtime_config.json": '{"temperature": 1.2}',
        }
        for filename, content in files.items():
            (legacy / "data" / filename).write_text(content, encoding="utf-8")

        framework = application.Application()
        framework._base_dir = str(root)
        manager = ModuleManager(root / "modules", framework.hook_manager)
        framework._module_manager = manager
        outer = web.Application()
        outer.router.add_route("*", "/api/ext/{tail:.*}", handle_ext_route)
        self.enterContext(patch.object(application, "_app", framework))
        self.enterContext(
            patch.object(
                cfg, "get", side_effect=lambda name, key=None, default=None: default
            )
        )
        self.enterContext(
            patch("core.module.manager._install_deps", new=AsyncMock(return_value=True))
        )
        self.enterContext(
            patch.object(
                auth,
                "validate_token",
                side_effect=lambda request: (
                    request.cookies.get(auth.SESSION_COOKIE) == "test-admin"
                ),
            )
        )
        self.addAsyncCleanup(manager.shutdown)
        client = await self.enterAsyncContext(TestClient(TestServer(outer)))
        panel = "/api/ext/aidev"
        external = panel + "/external"
        admin = {"Cookie": f"{auth.SESSION_COOKIE}=test-admin"}

        manager.discover()
        self.assertEqual(manager.list_modules()[0]["display_name"], "AI 开发助手")
        handlers = list(_pending_handlers)
        with patch("core.module.manager.report_error") as report_error:
            self.assertFalse(await manager.enable(name))
        report_error.assert_called_once()
        self.assertIn("旧版 AI 开发插件", manager.list_modules()[0]["error"])
        self.assertIsNone(match_route("GET", panel + "/config"))

        # 旧插件停用后，模块在冷启动阶段导入设置并兼容原有绑定。
        plugins = PluginManager(root / "plugins")
        plugins.disable_plugin(legacy_name)
        plugins.set_plugin_bots({legacy_name: ["assigned"], "caller": ["blocked"]})
        framework._ai_dev_store = SimpleNamespace(_data_dir=str(legacy / "data"))
        with plugin_bot_scope(plugins, "caller"):
            self.assertTrue(await manager.enable(name))
        framework._plugin_manager = plugins
        registry = BotRegistry(str(root / "data" / "logs"))
        registry._bots.update(
            {"assigned": SimpleNamespace(), "blocked": SimpleNamespace()}
        )
        framework._bot_registry = registry

        self.assertEqual(_pending_handlers, handlers)
        self.assertEqual(plugins.handler_count, 0)
        page = next(item for item in get_pages() if item["key"] == "ai-dev")
        self.assertEqual((page["source"], page["source_name"]), ("module", name))
        self.assertEqual(match_route("GET", panel + "/config")["owner"], "")
        self.assertEqual(manager.get_module(name).webpanel.toolmod.ROOT, str(root))
        self.assertEqual(Path(framework._ai_dev_store._data_dir), module_dir / "data")
        for filename, content in files.items():
            self.assertEqual(
                (legacy / "data" / filename).read_text(encoding="utf-8"), content
            )
        self.assertFalse((module_dir / "data" / "sessions.json").exists())
        self.assertFalse((module_dir / "data" / "events.jsonl").exists())

        response = await client.get(panel + "/config", headers=admin)
        self.assertEqual((await response.json())["config"]["temperature"], 1.2)
        response = await client.get(panel + "/sessions", headers=admin)
        self.assertEqual((await response.json())["sessions"], [])
        response = await client.get(panel + "/calls", headers=admin)
        self.assertEqual((await response.json())["events"], [])
        response = await client.post(panel + "/sessions", headers=admin, json={})
        new_session = (await response.json())["session"]["id"]

        issued = await client.post(
            external + "/access", headers=admin, json={"hours": 1}
        )
        key = (await issued.json())["key"]
        exchanged = await client.post(
            external + "/session", headers={"Authorization": f"Bearer {key}"}
        )
        token = (await exchanged.json())["access_token"]
        external_auth = {"Authorization": f"Bearer {token}"}
        response = await client.post(
            external + "/call", headers=external_auth, json={"name": "framework_status"}
        )
        self.assertEqual((await response.json())["result"]["running_bots"], 1)
        response = await client.post(
            external + "/call",
            headers=external_auth,
            json={"name": "reload_module", "arguments": {"name": name}},
        )
        self.assertEqual(response.status, 403)

        stream = await client.get(panel + "/stream", headers=admin)
        self.assertIn(b'"type":"init"', await stream.content.readline())
        self.assertTrue(await manager.reload(name))
        await asyncio.wait_for(stream.read(), timeout=3)
        response = await client.get(panel + "/sessions", headers=admin)
        self.assertEqual(
            [session["id"] for session in (await response.json())["sessions"]],
            [new_session],
        )
        self.assertEqual(
            (await client.get(external + "/tools", headers=external_auth)).status, 401
        )
        self.assertTrue(await manager.disable(name))
        self.assertEqual(
            (await client.get(panel + "/sessions", headers=admin)).status, 404
        )
        self.assertFalse(any(item["key"] == "ai-dev" for item in get_pages()))
