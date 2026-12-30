"""通过本地 HTTP 路由验证面板的选择、任务停止和历史重建。"""

import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ai_dev.services import central, config, tools
from ai_dev.storage.repository import AIStore
from ai_dev.web import routes
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


class WebTaskTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = AIStore(self.folder)
        self.sid = self.store.create_session()["id"]
        self.jobs = {}
        self.service = SimpleNamespace(supports_continuous_tools=True, complete=AsyncMock(return_value={"text": "done"}))
        self.enterContext(patch.object(routes, "_store", return_value=self.store))
        self.enterContext(patch.object(routes, "_jobs", return_value=self.jobs))
        self.enterContext(patch.object(routes, "_registered", True))
        self.enterContext(patch.object(routes, "_stream_tasks", set()))
        self.enterContext(patch.object(central, "get_service", return_value=self.service))
        self.enterContext(
            patch.object(
                central,
                "public_config",
                return_value={
                    "active_provider": "a",
                    "providers": [
                        {"id": "a", "enabled": True, "models": ["common", "other"]},
                        {"id": "b", "enabled": True, "models": ["common"]},
                    ],
                },
            )
        )
        self.enterContext(patch.object(config, "cfg", SimpleNamespace(get=lambda *_: None)))
        self.enterContext(
            patch.object(
                config,
                "_override_cache",
                {
                    "enabled": True,
                    "provider_id": "a",
                    "model_preference": "other",
                },
            )
        )
        app = web.Application()
        for method, path, handler in routes._ROUTES:
            app.router.add_route(method, path, handler)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))
        self.addAsyncCleanup(routes.stop_jobs)

    async def submit(self, **kwargs):
        payload = {"session_id": self.sid, "message": "分析这一轮记录", "mode": "analyze"}
        return await self.client.post("/chat", json={**payload, **kwargs})

    async def history(self):
        response = await self.client.get("/history", params={"session_id": self.sid})
        return await response.json()

    async def test_current_page_selection_overrides_changed_global_default(self):
        for selection, expected in (
            ({"provider_id": "b", "model": "common"}, ("b", "common")),
            ({"provider_id": "", "model": ""}, ("", "")),
            ({}, ("a", "other")),
        ):
            with self.subTest(selection=selection):
                self.assertEqual((await self.submit(**selection)).status, 202)
                await self.jobs[self.sid]["task"]
                self.assertEqual(self.jobs[self.sid]["status"], "completed")
                options = self.service.complete.await_args.kwargs
                self.assertEqual((options["provider_id"], options["model"]), expected)

    async def test_stop_in_flight_tool_has_one_terminal_event_and_replays_it(self):
        started = asyncio.Event()

        async def wait_for_tool(*_):
            started.set()
            await asyncio.Event().wait()

        async def complete(messages, **options):
            await options["tool_handler"]("list_dir", {})

        self.service.complete.side_effect = complete
        self.enterContext(patch.object(tools, "run_tool", wait_for_tool))
        request = {"session_id": self.sid, "request_id": "current"}
        self.assertEqual((await self.submit(**request)).status, 202)
        await asyncio.wait_for(started.wait(), 2)
        self.assertEqual((await self.submit(**request)).status, 202)
        self.assertEqual(self.service.complete.await_count, 1)
        self.assertEqual((await self.client.post("/clear", json=request)).status, 409)
        stale = {**request, "request_id": "previous"}
        self.assertEqual((await self.client.post("/task/stop", json=stale)).status, 409)
        for _ in range(2):
            response = await self.client.post("/task/stop", json=request)
            self.assertEqual((await response.json())["status"], "cancelled")
        task = await self.client.get("/task", params={"session_id": self.sid, "after": "0"})
        events = (await task.json())["events"]
        self.assertEqual([e["type"] for e in events], ["user", "tool_call", "tool_result", "info"])
        self.assertEqual(events[1]["data"]["id"], events[2]["data"]["id"])
        self.assertFalse(events[2]["data"]["ok"])
        self.assertTrue(events[2]["data"]["result"]["cancelled"])
        self.assertEqual((await self.history())["events"], events)
        self.assertEqual(AIStore(self.folder).session_events(self.sid), events)

    async def test_clear_drops_previous_task_and_replay_but_keeps_call_log(self):
        self.assertEqual((await self.submit()).status, 202)
        await self.jobs[self.sid]["task"]
        self.store.add_event("delta", {"text": "old"}, self.sid)
        response = await self.client.post("/clear", json={"session_id": self.sid})
        self.assertTrue((await response.json())["success"])
        history = await self.history()
        self.assertEqual((history["messages"], history["events"]), ([], []))
        self.assertEqual(history["task"]["status"], "idle")
        restored = AIStore(self.folder)
        self.assertEqual(restored.session_events(self.sid), [])
        self.assertEqual(len(restored.recent_events()), 2)
        new = restored.add_event("user", {"content": "new"}, self.sid)
        self.assertEqual(restored.session_events(self.sid), [new])

    async def test_stale_session_and_disabled_module_do_not_restart_tasks(self):
        self.store.delete_session(self.sid)
        self.assertEqual((await self.submit(request_id="old")).status, 404)
        with patch.object(config, "enabled", return_value=False):
            disabled = await self.submit(session_id="")
            self.assertEqual(disabled.status, 503)
            self.assertFalse((await disabled.json())["retryable"])
        self.assertEqual(self.store.list_sessions(), [])
        self.assertFalse(self.jobs)
        self.service.complete.assert_not_awaited()

    async def test_shutdown_before_first_dispatch_records_cancelled_once(self):
        task = asyncio.create_task(asyncio.sleep(60))
        job = {"session_id": self.sid, "status": "running", "task": task}
        self.jobs[self.sid] = job
        await routes.stop_jobs()
        self.assertTrue(task.cancelled())
        self.assertEqual(job["status"], "cancelled")
        self.assertFalse(self.jobs)
        self.assertEqual([e["type"] for e in self.store.session_events(self.sid)], ["info"])
