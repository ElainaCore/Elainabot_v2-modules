"""从模块仓库根目录运行，PYTHONPATH 指向 ElainaBot v2 框架根目录。"""

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
from core.plugin import bot_scope

from ai_dev.runtime import MODULE_DIR
from ai_dev.services import external_development as development
from ai_dev.services import external_skills as packages
from ai_dev.services.external_grants import GrantStore
from ai_dev.services.external_schema import OperationError
from ai_dev.services.external_skills import SKILLS, AccessScope
from ai_dev.services.external_tools import resolve_call
from ai_dev.web import external, external_ws


class SkillPackages(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_workflow_and_schemas(self):
        scopes = (
            AccessScope(True),
            AccessScope(False),
            AccessScope(False, delivery=development.PluginDelivery(lambda: False)),
        )
        for scope in scopes:
            for key, skill in scope.skills.items():
                with self.subTest(skill=key, read_only=scope.read_only):
                    package = await scope.load_skill(key)
                    names = [name for name in skill.tools if name in scope.tools]
                    self.assertEqual(package["tools"], names)
                    self.assertEqual([s["name"] for s in package["tool_schemas"]], names)
                    for schema in package["tool_schemas"]:
                        name = schema["name"]
                        tool = scope.tools[name]
                        self.assertEqual(
                            schema["parameters"], tool.schema(name)["function"]["parameters"]
                        )
                        if scope.read_only:
                            self.assertTrue(schema["read_only"])
                    steps = [s["tool"] for s in package["workflow"]["steps"]]
                    self.assertEqual(steps, [n for n, _ in skill.steps if n in names])
                    if scope.read_only and SKILLS[key].read_only_description:
                        self.assertEqual(package["description"], SKILLS[key].read_only_description)
        self.assertNotIn("refresh", scopes[0].tools["market_list"].optional)
        self.assertNotIn("test_plugin", scopes[1].tools)
        self.assertIn("test_plugin", scopes[2].tools)
        for scope in scopes[:2]:
            package = await scope.load_skill("plugin-development")
            self.assertNotIn("install_plugin", package["tools"])
            self.assertEqual(
                package["description"], SKILLS["plugin-development"].read_only_description
            )
        self.assertEqual(
            scopes[2].skills["plugin-development"].description,
            SKILLS["plugin-development"].description,
        )

    async def test_resource_is_scoped_to_its_own_package(self):
        scope = AccessScope(True, ["framework-health", "plugin-development"])
        with self.assertRaises(OperationError):
            await scope.load_skill("framework-health", "templates/main.py.txt")
        with self.assertRaises(OperationError):
            await scope.load_skill("plugin-delivery", "tools/zip_request.py")
        with self.assertRaises(OperationError):
            resolve_call("install_plugin", {}, scope.tools)
        with self.assertRaises(OperationError):
            resolve_call(
                "load_skill", {"skill_id": "framework-health", "resource": []}, scope.tools
            )

    async def test_published_files_and_example_requests(self):
        scope = AccessScope(False, delivery=development.PluginDelivery(lambda: False))
        for key in SKILLS:
            package = await scope.load_skill(key)
            self.assertTrue(package["workflow"]["steps"], key)
            self.assertTrue(package["resources"], key)
            for entry in package["resources"]:
                self.assertNotIn("content", entry)
                args = {"skill_id": key, "resource": entry["path"]}
                result = await resolve_call("load_skill", args, scope.tools)(**args)
                source = MODULE_DIR / "skills" / key / entry["path"]
                self.assertEqual(result["content"], source.read_text(encoding="utf-8"))
                if entry["path"].startswith("examples/"):
                    example = json.loads(result["content"])
                    self.assertIn(example["name"], package["tools"])
                    scope.tools[example["name"]].validate(example["arguments"])
        self.assertEqual(len(scope.resources), sum(len(s.resources) for s in SKILLS.values()))

    def test_legacy_entry_and_invalid_manifest(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(packages, "MODULE_DIR", Path(temp).resolve()),
        ):
            folder = packages.MODULE_DIR / "skills" / "example"
            folder.mkdir(parents=True)
            entry = folder / "SKILL.md"
            header = "---\nname: example\ndescription: test\nmetadata:\n  title: Test\n  tools: framework_status\n"
            entry.write_text(header + "---\nGuide", encoding="utf-8")
            self.assertEqual(packages._read_skills()["example"].instructions, "Guide")
            for relative in (
                "../other.md",
                "resources/../other.md",
                "tools/code.exe",
                "data/secret.json",
            ):
                with self.assertRaises(ValueError):
                    packages._read_resources(folder, {relative: "test"})
            (folder / "workflows").mkdir()
            (folder / "workflows" / "test.yaml").write_text(
                "title: Test\nsteps:\n  - tool: list_bots\n    action: test\n", encoding="utf-8"
            )
            entry.write_text(
                header + "  workflow: workflows/test.yaml\n---\nGuide", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                packages._read_skills()

    async def test_template_and_local_zip_helper(self):
        scope = AccessScope(True, ["plugin-development", "plugin-delivery"])
        source = await scope.load_skill("plugin-development", "templates/main.py.txt")
        cases = await scope.load_skill("plugin-development", "templates/cases.json")
        files = [{"path": "main.py", "content": source["content"]}]
        check = await development.check_plugin(files)
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "hello.zip"
            with zipfile.ZipFile(archive, "w") as target:
                target.writestr("main.py", source["content"])
            script = MODULE_DIR / "skills" / "plugin-delivery" / "tools" / "zip_request.py"
            output = await asyncio.to_thread(
                subprocess.check_output, [sys.executable, "-I", "-B", script, archive], timeout=10
            )
            request = json.loads(output)
            self.assertEqual(request["name"], "check_plugin_zip")
            call = resolve_call(request["name"], request["arguments"], scope.tools)
            self.assertEqual(await call(**request["arguments"]), check)
        # 独立验证随包模板。仅运行临时进程，不安装插件或连接真实机器人。
        root = Path(bot_scope.__file__).resolve().parents[2]
        with patch.object(development, "FRAMEWORK_ROOT", root):
            result = await asyncio.to_thread(
                development._trial,
                "hello_demo",
                development._sources(files),
                json.loads(cases["content"]),
            )
        self.assertTrue(result["passed"], result)
        self.assertEqual([c["matched"] for c in result["cases"]], [True, True, False])


class SkillTransports(AioHTTPTestCase):
    async def get_application(self):
        self.enterContext(
            patch.multiple(external, _registered=True, _store=GrantStore(), _scopes={})
        )
        self.enterContext(patch.object(external.aiconfig, "enabled", return_value=True))
        self.enterContext(patch.object(external_ws, "_STREAMS", {}))
        app = web.Application()
        for method, path, handler, admin in external._ROUTES:
            if not admin:
                app.router.add_route(method, path, handler)
        return app

    def headers(self, protocol):
        settings = external._settings(
            {"protocol": protocol, "read_only": True, "skill_ids": ["framework-health"]}
        )
        _, key = external._store.issue(settings)
        return {"Authorization": "Bearer " + key}

    async def test_http_and_websocket(self):
        headers = self.headers("http")
        args = {"skill_id": "framework-health"}
        response = await self.client.get("/skills", headers=headers, params=args)
        skill = (await response.json())["skill"]
        self.assertIn("instructions", skill)
        args["resource"] = skill["resources"][0]["path"]
        response = await self.client.get("/skills", headers=headers, params=args)
        resource = (await response.json())["skill"]
        call = {"name": "load_skill", "arguments": args}
        response = await self.client.post("/call", headers=headers, json=call)
        self.assertEqual((await response.json())["result"], resource)
        async with self.client.ws_connect("/ws", headers=headers) as ws:
            ready = await ws.receive_json(timeout=5)
            self.assertEqual([s["name"] for s in ready["skills"]], ["framework-health"])
            await ws.send_json({"id": 1, "method": "tools/call", "params": call})
            self.assertEqual((await ws.receive_json(timeout=5))["result"], resource)
        for params, status in (
            ({"resource": args["resource"]}, 400),
            ({"skill_id": "plugin-development"}, 404),
            ({**args, "resource": "templates/cases.json"}, 404),
            ({**args, "resource": "../README.md"}, 404),
        ):
            response = await self.client.get("/skills", headers=headers, params=params)
            self.assertEqual(response.status, status)

    async def test_mcp_resource_scope_and_prompt(self):
        headers = self.headers("mcp")

        async def rpc(method, **params):
            data = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            response = await self.client.post("/mcp", headers=headers, json=data)
            return await response.json()

        info = await rpc(
            "initialize",
            protocolVersion="2025-11-25",
            capabilities={},
            clientInfo={"name": "test", "version": "1"},
        )
        self.assertIn("resources", info["result"]["capabilities"])
        resources = (await rpc("resources/list"))["result"]["resources"]
        expected = {item.uri: item.content for item in SKILLS["framework-health"].resources}
        self.assertEqual({item["uri"] for item in resources}, set(expected))
        prompt = (await rpc("prompts/get", name="framework-health"))["result"]
        for item in resources:
            uri = item["uri"]
            self.assertIn(uri, prompt["messages"][0]["content"]["text"])
            result = (await rpc("resources/read", uri=uri))["result"]["contents"][0]
            self.assertEqual(result["text"], expected[uri])
        for uri in (SKILLS["plugin-development"].resources[0].uri, "file:///README.md", []):
            self.assertIn("error", await rpc("resources/read", uri=uri))
        external.revoke()
        response = await self.client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "resources/read",
                "params": {"uri": resources[0]["uri"]},
            },
        )
        self.assertEqual(response.status, 401)
