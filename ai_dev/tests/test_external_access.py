import asyncio
import base64
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from modules.ai_dev.services import external_panel, external_tools
from modules.ai_dev.web import external
from core.message.sender import MessageSender
from core.storage.log import LogService
from web import auth as panel_auth
from web.api import get_routes, handle_ext_route
from web.tools._message import shared as message_shared


class ExternalAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(external.aiconfig, "enabled", return_value=True))
        self.proxy_trusted = self.enterContext(
            patch.object(external, "_trust_forwarded", return_value=False)
        )
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(external._PROXY_SECRET_ENV, None)
        self.enterContext(patch.object(external.aiconfig, "_override_cache", None))
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.object(external.aiconfig, "_OVERRIDE_FILE", str(Path(temp) / "runtime.json"))
        )
        self.enterContext(
            patch.object(
                panel_auth,
                "validate_token",
                side_effect=lambda request: (
                    request.cookies.get(panel_auth.SESSION_COOKIE) == "test-admin"
                ),
            )
        )
        external.start()
        self.addCleanup(external.stop)
        app = web.Application()
        app.router.add_route("*", "/api/ext/{tail:.*}", handle_ext_route)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))
        self.root = "/api/ext/aidev/external"
        self.admin = {"Cookie": f"{panel_auth.SESSION_COOKIE}=test-admin"}

    @staticmethod
    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    async def issue(self, hours=2):
        response = await self.client.post(
            self.root + "/access", headers=self.admin, json={"hours": hours}
        )
        self.assertEqual(response.status, 201)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return await response.json()

    async def exchange(self, key):
        return await self.client.post(self.root + "/session", headers=self.bearer(key))

    async def get_token(self):
        response = await self.exchange((await self.issue())["key"])
        self.assertEqual(response.status, 201)
        return (await response.json())["access_token"]

    async def test_concurrent_exchange_only_activates_once_and_starts_the_timer(
        self,
    ):
        clock = SimpleNamespace(time=Mock(return_value=50_000), monotonic=Mock(return_value=100))
        with patch.object(external, "time", clock):
            issued = await self.issue()
            self.assertEqual(issued["state"], "pending")
            self.assertIsNone(issued["expires_at"])
            self.assertIsNone(issued["client_ip"])
            clock.time.return_value += 30_000
            clock.monotonic.return_value += 30_000
            responses = await asyncio.gather(
                *(self.exchange(issued["key"]) for _ in range(5))
            )
            response = await self.client.get(self.root + "/access", headers=self.admin)
            status = await response.json()
        self.assertEqual(
            sorted(response.status for response in responses), [201, 401, 401, 401, 401]
        )
        session = await next(
            response for response in responses if response.status == 201
        ).json()
        self.assertEqual(session["expires_at"], 80_000 + 2 * 3600)
        self.assertEqual(
            status,
            {
                "success": True,
                "state": "connected",
                "available": True,
                "allow_http": False,
                "network_address": None,
                "unavailable_reason": "",
                "expires_at": session["expires_at"],
                "client_ip": "127.0.0.1",
                "grant_id": issued["grant_id"],
            },
        )

    async def test_credentials_are_independent_of_panel_authentication(self):
        issued = await self.issue()
        tools = self.root + "/tools"
        self.assertEqual((await self.client.get(tools, headers=self.admin)).status, 401)
        self.assertEqual(
            (await self.client.get(tools, headers=self.bearer(issued["key"]))).status,
            401,
        )
        self.assertEqual(
            (
                await self.client.post(self.root + "/session?key=" + issued["key"])
            ).status,
            401,
        )
        session = await (await self.exchange(issued["key"])).json()
        token = self.bearer(session["access_token"])
        self.assertEqual(
            (await self.client.get(self.root + "/access", headers=token)).status, 401
        )
        self.assertEqual(
            (await self.client.delete(self.root + "/access", headers=token)).status, 401
        )
        duplicates = list(token.items()) * 2
        self.assertEqual((await self.client.get(tools, headers=duplicates)).status, 401)
        response = await self.client.get(tools, headers=token)
        self.assertEqual(response.status, 200)
        names = {item["function"]["name"] for item in (await response.json())["tools"]}
        self.assertIn("framework_status", names)
        self.assertTrue(
            names.isdisjoint(
                {"run_tests", "write_file", "read_file", "execute", "batch_read"}
            )
        )

    async def test_reissue_revoke_and_expiry(self):
        previous = await self.issue()
        session = await self.get_token()
        self.assertEqual((await self.exchange(previous["key"])).status, 401)
        issued = await self.issue()
        self.assertNotEqual(issued["grant_id"], previous["grant_id"])
        self.assertEqual(
            (
                await self.client.get(
                    self.root + "/tools", headers=self.bearer(session)
                )
            ).status,
            401,
        )
        new_session = (await (await self.exchange(issued["key"])).json())["access_token"]
        self.assertEqual(
            (
                await self.client.delete(self.root + "/access", headers=self.admin)
            ).status,
            200,
        )
        self.assertEqual(
            (
                await self.client.get(
                    self.root + "/tools", headers=self.bearer(new_session)
                )
            ).status,
            401,
        )
        expired_session = await self.get_token()
        external._grant.deadline = time.monotonic() - 1
        self.assertEqual(
            (
                await self.client.get(
                    self.root + "/tools", headers=self.bearer(expired_session)
                )
            ).status,
            401,
        )

    async def test_disable_and_unload_clear_authorization(self):
        session = self.bearer(await self.get_token())
        external.aiconfig.enabled.return_value = False
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=session)).status, 503
        )
        external.aiconfig.enabled.return_value = True
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=session)).status, 401
        )
        session = self.bearer(await self.get_token())
        external.stop()
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=session)).status, 404
        )
        external.start()
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=session)).status, 401
        )

    async def test_transport_and_admin_request_checks(self):
        for hours in (True, 0, 25, 1.5, "2"):
            response = await self.client.post(
                self.root + "/access", headers=self.admin, json={"hours": hours}
            )
            self.assertEqual(response.status, 400, hours)
        response = await self.client.post(
            self.root + "/access",
            headers={**self.admin, "Origin": "https://other.example"},
            json={"hours": 1},
        )
        self.assertEqual(response.status, 403)
        secret = self.bearer((await self.issue())["key"])
        plaintext = {**secret, "X-Forwarded-Proto": "http"}
        https = {**secret, "X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.1"}
        self.assertEqual(
            (await self.client.post(self.root + "/session", headers=plaintext)).status,
            403,
        )
        self.assertEqual((await self.client.post(self.root + "/session", headers=https)).status, 403)
        self.proxy_trusted.return_value = True
        self.assertEqual((await self.client.post(self.root + "/session", headers=https)).status, 201)
        request = make_mocked_request("POST", "/", headers=https)
        request.transport.get_extra_info.side_effect = {"peername": ("192.0.2.1", 12345)}.get
        self.assertFalse(external._secure_transport(request))

    async def test_admin_can_enable_http_and_switching_transport_revokes_grants(self):
        settings = self.root + "/settings"
        self.proxy_trusted.return_value = True
        plaintext = {"X-Forwarded-Proto": "http", "X-Forwarded-For": "192.0.2.20"}
        admin_http = {**self.admin, **plaintext}
        token = self.bearer(await self.get_token())

        async def set_http(value, headers):
            return await self.client.post(settings, headers=headers, json={"allow_http": value})

        self.assertEqual((await set_http(True, token)).status, 401)
        self.assertEqual((await set_http("true", admin_http)).status, 400)
        response = await self.client.get(self.root + "/access", headers=admin_http)
        self.assertFalse((await response.json())["available"])

        response = await set_http(True, admin_http)
        self.assertEqual(response.status, 200)
        status = await response.json()
        self.assertTrue(status["allow_http"] and status["available"])
        self.assertEqual(status["state"], "inactive")
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=token)).status, 401
        )
        external.aiconfig._override_cache = None
        response = await self.client.post(
            self.root + "/access", headers=admin_http, json={"hours": 1}
        )
        self.assertEqual(response.status, 201)
        key = self.bearer((await response.json())["key"])
        response = await self.client.post(self.root + "/session", headers={**key, **plaintext})
        self.assertEqual(response.status, 201)
        token = self.bearer((await response.json())["access_token"])
        self.assertEqual((await set_http(True, admin_http)).status, 200)
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers={**token, **plaintext})).status,
            200,
        )
        self.assertEqual((await set_http(False, admin_http)).status, 200)
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers={**token, **plaintext})).status,
            403,
        )
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=token)).status, 401
        )

    async def test_session_is_bound_to_the_observed_ip_for_every_external_route(self):
        self.proxy_trusted.return_value = True
        issued = await self.issue()
        forwarded = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.7"}
        response = await self.client.post(
            self.root + "/session",
            headers={**self.bearer(issued["key"]), "X-Forwarded-Proto": "https"},
        )
        self.assertEqual(response.status, 403)
        response = await self.client.post(
            self.root + "/session", headers={**self.bearer(issued["key"]), **forwarded}
        )
        self.assertEqual(response.status, 201)
        session = self.bearer((await response.json())["access_token"])
        wrong = {**session, **forwarded, "X-Forwarded-For": "192.0.2.23"}
        for path in ("/tools", "/interfaces"):
            response = await self.client.get(self.root + path, headers=wrong)
            self.assertEqual(response.status, 403)
            self.assertIn("IP 不一致", (await response.json())["error"])
        with patch.object(external_tools, "resolve_call") as resolve:
            response = await self.client.post(
                self.root + "/call", headers=wrong, json={"name": "framework_status"}
            )
            self.assertEqual(response.status, 403)
            resolve.assert_not_called()
        duplicate_headers = [
            *session.items(),
            ("X-Forwarded-Proto", "https"),
            ("X-Forwarded-For", "192.0.2.7"),
            ("X-Forwarded-For", "192.0.2.23"),
        ]
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=duplicate_headers)).status,
            403,
        )
        chain = {**wrong, "X-Forwarded-For": "192.0.2.7, 192.0.2.23"}
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=chain)).status, 403
        )
        mapped = {**session, **forwarded, "X-Forwarded-For": "::ffff:192.0.2.7"}
        self.assertEqual(
            (await self.client.get(self.root + "/tools", headers=mapped)).status, 200
        )
        self.assertEqual((await self.exchange(issued["key"])).status, 401)
        state = await self.client.get(self.root + "/access", headers=self.admin)
        self.assertEqual((await state.json())["client_ip"], "192.0.2.7")

    def test_direct_peer_requires_an_actual_ip_and_rejects_forged_headers(self):
        def direct_request(**headers):
            request = make_mocked_request("GET", "/", headers={"Host": "bot.example.test", **headers})
            request.transport.get_extra_info.side_effect = {
                "peername": ("198.51.100.4", 12400)
            }.get
            return request

        self.assertEqual(external._client_ip(direct_request()), "198.51.100.4")
        spoofed = direct_request(**{"X-Forwarded-For": "192.0.2.7"})
        self.assertIsNone(external._client_ip(spoofed))
        self.proxy_trusted.return_value = True
        self.assertIsNone(external._client_ip(spoofed))

    async def test_shared_cdn_edge_uses_the_verified_client_ip_for_binding(self):
        self.proxy_trusted.return_value = True
        secret = "test_environment_proxy_secret_do_not_use"
        issued = await self.issue()
        key = self.bearer(issued["key"])
        cdn = {
            "X-Forwarded-Proto": "https",
            "X-Forwarded-For": "198.51.100.91",
            "CF-Connecting-IP": "192.0.2.10",
            "CDN-Loop": "cloudflare",
        }
        session_path = self.root + "/session"
        tools_path = self.root + "/tools"
        response = await self.client.post(session_path, headers={**key, **cdn})
        self.assertEqual(response.status, 403)

        os.environ[external._PROXY_SECRET_ENV] = secret
        plain = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.10"}
        response = await self.client.post(session_path, headers={**key, **plain})
        self.assertEqual(response.status, 403)
        proxy = {**cdn, external._PROXY_TOKEN_HEADER: secret}
        spoofed_token = {
            **proxy,
            external._PROXY_TOKEN_HEADER: "not_the_secret_even_though_the_format_matches",
            external._PROXY_IP_HEADER: "192.0.2.10",
        }
        response = await self.client.post(session_path, headers={**key, **spoofed_token})
        self.assertEqual(response.status, 403)
        response = await self.client.post(
            session_path, headers={**key, **proxy, external._PROXY_IP_HEADER: "192.0.2.10"}
        )
        self.assertEqual(response.status, 201)
        session = self.bearer((await response.json())["access_token"])

        for address, expected in (("::ffff:192.0.2.10", 200), ("192.0.2.11", 403)):
            # 伪造 CF-Connecting-IP 不影响绑定，即使两个访客共用同一个 CDN 节点。
            headers = {**session, **proxy, external._PROXY_IP_HEADER: address}
            response = await self.client.get(tools_path, headers=headers)
            self.assertEqual(response.status, expected)
        response = await self.client.get(
            tools_path,
            headers=[
                *{**session, **proxy}.items(),
                (external._PROXY_IP_HEADER, "192.0.2.10"),
                (external._PROXY_IP_HEADER, "192.0.2.11"),
            ],
        )
        self.assertEqual(response.status, 403)
        status = await self.client.get(self.root + "/access", headers=self.admin)
        self.assertEqual((await status.json())["client_ip"], "192.0.2.10")

    def test_cdn_and_proxy_claims_from_a_nonlocal_peer_are_rejected(self):
        self.proxy_trusted.return_value = True
        secret = "test_environment_proxy_secret_do_not_use"
        os.environ[external._PROXY_SECRET_ENV] = secret
        for fields in (
            {"True-Client-IP": "192.0.2.10"},
            {"CF-Ray": "example"},
            {"Fastly-Client-IP": "192.0.2.10"},
            {external._PROXY_TOKEN_HEADER: secret, external._PROXY_IP_HEADER: "192.0.2.10"},
        ):
            request = make_mocked_request("GET", "/", headers=fields)
            request.transport.get_extra_info.side_effect = {
                "peername": ("198.51.100.91", 12400)
            }.get
            self.assertIsNone(external._client_ip(request))

    def test_proxy_address_must_be_an_actual_non_proxy_address(self):
        self.proxy_trusted.return_value = True
        for value in ("", "unknown", "127.0.0.1", "0.0.0.0", "241.1.2.3", "224.0.0.1", "fe80::10%2"):
            request = make_mocked_request("GET", "/", headers={"X-Forwarded-For": value})
            request.transport.get_extra_info.side_effect = {"peername": ("127.0.0.1", 12400)}.get
            self.assertIsNone(external._client_ip(request), value)

    def test_local_panel_prefers_public_listener_and_uses_runtime_port(self):
        listener = SimpleNamespace(
            addresses=[("0.0.0.0", 5281), ("10.1.2.9", 5280)],
        )
        app = SimpleNamespace(_http_server=SimpleNamespace(_runner=listener))
        addresses = ["192.168.1.20", "93.184.216.34"]

        def request(host, **headers):
            result = make_mocked_request("GET", "/", headers={"Host": host, **headers})
            result.transport.get_extra_info.side_effect = {
                "sockname": ("127.0.0.1", 5281), "peername": ("127.0.0.1", 42113)
            }.get
            return result

        with (
            patch("core.application.get_app", return_value=app),
            patch("core.server.http_server._panel_hosts", return_value=addresses),
        ):
            prefix = "/api/ext/aidev/external"
            self.assertEqual(
                external._network_address(request("localhost:5281")),
                "http://93.184.216.34:5281" + prefix,
            )
            self.assertIsNone(external._network_address(request("bot.example.test:8443")))
            self.assertIsNone(
                external._network_address(request("localhost:5281", **{"X-Forwarded-Proto": "https"}))
            )
            listener.addresses = [("::", 5281, 0, 0)]
            addresses[:] = ["fd00::20"]
            self.assertEqual(
                external._network_address(request("[::1]:5281")),
                "http://[fd00::20]:5281" + prefix,
            )
            addresses[:] = ["127.0.0.1"]
            self.assertIsNone(external._network_address(request("localhost:5281")))

    async def test_tool_calls_are_validated_and_dispatch_to_framework(self):
        headers = self.bearer(await self.get_token())
        path = self.root + "/call"
        for name, args, status in (
            ("write_file", {}, 404),
            ("list_bots", {"path": "anything"}, 400),
            ("set_bot_enabled", {"appid": "123", "enabled": "false"}, 400),
            (
                "set_framework_setting",
                {"key": "web.admin_password", "value": "test"},
                400,
            ),
            (
                "set_framework_setting",
                {"key": "web.framework_name", "value": "${SECRET}"},
                400,
            ),
        ):
            response = await self.client.post(
                path, headers=headers, json={"name": name, "arguments": args}
            )
            self.assertEqual(response.status, status, await response.text())

        app = SimpleNamespace(
            _bots={"bot": None},
            plugin_manager=SimpleNamespace(plugins={}, handler_count=0),
            module_manager=SimpleNamespace(list_modules=lambda: [{"enabled": True}]),
        )
        with patch.object(external_tools, "_app", return_value=app):
            response = await self.client.post(
                path, headers=headers, json={"name": "framework_status"}
            )
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["result"]["running_bots"], 1)

    async def test_revoke_while_call_is_reading_body(self):
        headers = self.bearer(await self.get_token())
        reading, finish = asyncio.Event(), asyncio.Event()
        read_json = external._json_object

        async def pause_after_read(request, limit):
            value = await read_json(request, limit)
            reading.set()
            await finish.wait()
            return value

        call = AsyncMock()
        with (
            patch.object(external, "_json_object", side_effect=pause_after_read),
            patch.object(
                external_tools,
                "resolve_call",
                return_value=call,
            ),
        ):
            pending = asyncio.create_task(
                self.client.post(
                    self.root + "/call",
                    headers=headers,
                    json={"name": "framework_status"},
                )
            )
            try:
                await asyncio.wait_for(reading.wait(), timeout=3)
                self.assertEqual(
                    (
                        await self.client.delete(
                            self.root + "/access", headers=self.admin
                        )
                    ).status,
                    200,
                )
            finally:
                finish.set()
                response = await asyncio.wait_for(pending, timeout=3)
        self.assertEqual(response.status, 401)
        call.assert_not_awaited()

    async def test_interface_catalog_matches_framework_routes_and_requires_session(
        self,
    ):
        path = self.root + "/interfaces"
        self.assertEqual((await self.client.get(path, headers=self.admin)).status, 401)
        response = await self.client.get(
            path, headers=self.bearer(await self.get_token())
        )
        self.assertEqual(response.status, 200)
        routes = {
            (row["method"], row["path"]): row
            for row in (await response.json())["interfaces"]
        }
        self.assertEqual(
            set(routes),
            {(route.method, route.path) for route in get_routes()}
            | {("GET", "/health")},
        )
        self.assertIn("set_bot_enabled", routes["POST", "/api/bots/toggle"]["tools"])
        self.assertIn("get_statistics", routes["GET", "/api/statistics/chart"]["tools"])
        self.assertIn(
            "get_chat_history", routes["POST", "/api/message/history"]["tools"]
        )
        self.assertIn(
            "start_framework_update", routes["POST", "/api/update/start"]["tools"]
        )
        for path in (
            "/api/auth/login",
            "/api/database/sql",
            "/api/plugins/save",
            "/api/openapi/v2/proxy",
        ):
            self.assertEqual(routes["POST", path]["tools"], [])
            self.assertTrue(routes["POST", path]["reason"])
        declared = {item["function"]["name"] for item in external_tools.tool_schemas()}
        self.assertTrue(
            {name for row in routes.values() for name in row["tools"]} <= declared
        )

    async def test_adapters_check_bot_binding_and_path_arguments(self):
        headers = self.bearer(await self.get_token())
        sender = SimpleNamespace(delete_panel=AsyncMock(return_value=(True, {})))
        bound = SimpleNamespace(sender=sender)
        app = SimpleNamespace(
            get_bot=lambda appid: bound if appid == "assigned" else None
        )
        with (
            patch.object(external_panel, "get_app", return_value=app),
            patch.object(external_panel.menu, "_manager", app),
        ):
            for appid, value, status in (
                ("unassigned", "panel_A", 404),
                ("assigned", "../menu", 400),
                ("assigned", "panel_A", 200),
            ):
                response = await self.client.post(
                    self.root + "/call",
                    headers=headers,
                    json={
                        "name": "delete_qq_panel",
                        "arguments": {"appid": appid, "panel_id": value},
                    },
                )
                self.assertEqual(response.status, status, await response.text())
            response = await self.client.post(
                self.root + "/call",
                headers=headers,
                json={
                    "name": "save_qq_panel_changes",
                    "arguments": {
                        "appid": "assigned",
                        "changes": [{"panel_id": "../menu"}],
                    },
                },
            )
            self.assertEqual(response.status, 400)
        sender.delete_panel.assert_awaited_once_with("panel_A")

    async def test_update_only_accepts_official_version_arguments(self):
        headers = self.bearer(await self.get_token())
        updater = SimpleNamespace(start_update=Mock(return_value=object()))
        with patch.object(external_panel.updates, "_updater", updater):
            for args, status in (
                ({"mirror": "https://example.test"}, 400),
                ({"version": "https://example.test"}, 400),
                ({"version": "0f1e2d3c", "auto_restart": True}, 200),
            ):
                response = await self.client.post(
                    self.root + "/call",
                    headers=headers,
                    json={
                        "name": "start_framework_update",
                        "arguments": args,
                    },
                )
                self.assertEqual(response.status, status, await response.text())
        updater.start_update.assert_called_once_with(
            "0f1e2d3c", force=False, skip_backup=False, auto_restart=True, mirror=None
        )

    async def test_database_queries_use_fixed_tables_and_parameterize_search(self):
        headers = self.bearer(await self.get_token())
        query = Mock(return_value=[{"user_id": "user_1", "name": "one", "state": 0}])
        app = SimpleNamespace(
            get_bot=lambda appid: SimpleNamespace(
                log_service=SimpleNamespace(query_data=query)
            )
        )
        search = "test_%'"
        with patch.object(external_tools, "_app", return_value=app):
            for table, status in (("users; other", 400), ("users", 200)):
                response = await self.client.post(
                    self.root + "/call",
                    headers=headers,
                    json={
                        "name": "query_bot_data",
                        "arguments": {
                            "appid": "assigned",
                            "table": table,
                            "search": search,
                        },
                    },
                )
                self.assertEqual(response.status, status, await response.text())
        query.assert_called_once()
        sql, params = query.call_args.args
        self.assertNotIn(search, sql)
        self.assertIn(search, params)

    def message_fixture(self, post, delete, *, use_union_id=False):
        store = LogService(
            Path(self.enterContext(tempfile.TemporaryDirectory())), "bot_1"
        )
        self.addAsyncCleanup(store.shutdown)
        sender = MessageSender(SimpleNamespace(appid="bot_1"))
        sender.bind_instance(log_service=store, bot_name="Fixture bot")
        bot = SimpleNamespace(appid="bot_1", sender=sender, log_service=store)
        app = SimpleNamespace(
            get_bot=lambda appid: bot if appid == "bot_1" else None,
            _bots={"bot_1": bot},
        )
        self.enterContext(patch.object(external_tools, "_app", return_value=app))
        self.enterContext(patch.object(message_shared, "_bot_manager", app))
        self.enterContext(patch.object(MessageSender, "post_json", post))
        self.enterContext(patch.object(MessageSender, "delete", delete))
        self.enterContext(
            patch.object(
                external_tools.cfg,
                "get",
                side_effect=lambda name, key, default=None: default,
            )
        )
        self.enterContext(
            patch.object(
                external_tools.cfg,
                "get_bot_setting",
                side_effect=lambda appid, key, default=None: (
                    use_union_id
                    if key == "identity.use_union_id_for_group"
                    else default
                ),
            )
        )
        return store

    async def test_send_get_search_and_recall_exact_message_in_native_history(self):
        post = AsyncMock(
            return_value=(
                True,
                {"msg_id": "sent_msg", "ext_info": {"ref_idx": "REFIDX_test"}},
            )
        )
        delete = AsyncMock(return_value=(True, {}))
        store = self.message_fixture(post, delete)
        store.add_sync(
            "message",
            {
                "group_id": "group_1",
                "user_id": "human",
                "message_id": "received_msg",
                "reference_id": "REFIDX_received",
                "content": "incoming record",
                "direction": "receive",
            },
        )
        store.add_sync(
            "message",
            {
                "group_id": "other_group",
                "message_id": "sent_msg",
                "content": "another conversation",
                "direction": "send",
            },
        )
        headers = self.bearer(await self.get_token())

        async def call(name, arguments, status=200):
            response = await self.client.post(
                self.root + "/call",
                headers=headers,
                json={"name": name, "arguments": arguments},
            )
            self.assertEqual(response.status, status, await response.text())
            return (await response.json()).get("result")

        sent = await call(
            "send_qq_message",
            {
                "appid": "bot_1",
                "target_type": "group",
                "target_id": "group_1",
                "text": "literal % reminder",
                "message_id": "received_msg",
                "quote_message_id": "received_msg",
            },
        )
        self.assertEqual(
            sent,
            {"sent": True, "message_id": "sent_msg", "reference_id": "REFIDX_test"},
        )
        endpoint, payload = post.await_args.args
        self.assertEqual(endpoint, "/v2/groups/group_1/messages")
        self.assertEqual(payload["msg_id"], "received_msg")
        self.assertEqual(payload["message_reference"]["message_id"], "REFIDX_received")

        chat = {"appid": "bot_1", "chat_type": "group", "chat_id": "group_1"}
        page = await call("get_chat_history", {**chat, "limit": 1})
        self.assertEqual(page["last_msg_id"], "received_msg")
        self.assertEqual(page["messages"][0]["message_id"], "sent_msg")
        self.assertEqual(
            (
                await call(
                    "get_chat_history",
                    {**chat, "cursor": page["next_cursor"], "limit": 1},
                )
            )["messages"][0]["message_id"],
            "received_msg",
        )
        hits = await call("search_chat_messages", {**chat, "keyword": "%"})
        self.assertEqual([row["message_id"] for row in hits["messages"]], ["sent_msg"])

        args = {**chat, "message_id": sent["message_id"]}
        await call("recall_qq_message", {**args, "message_id": "../another"}, 400)
        recall = await call("recall_qq_message", args)
        self.assertEqual(
            recall,
            {"recalled": True, "message_id": "sent_msg", "history_updated": True},
        )
        self.assertTrue((await call("get_qq_message", args))["message"]["recalled"])
        self.assertFalse(
            (await call("get_qq_message", {**args, "chat_id": "other_group"}))[
                "message"
            ]["recalled"]
        )
        await call("recall_qq_message", args)
        delete.assert_awaited_once_with("/v2/groups/group_1/messages/sent_msg")

    async def test_private_image_is_logged_and_recall_uses_resolved_openid(self):
        post = AsyncMock(
            side_effect=[
                (True, {"file_info": "uploaded"}),
                (True, {"message_id": "image_msg"}),
            ]
        )
        delete = AsyncMock(side_effect=[(False, {}), (True, {})])
        store = self.message_fixture(post, delete, use_union_id=True)
        with store._transaction(store._resolve_db_path("data"), "data") as conn:
            conn.execute(
                "INSERT INTO c2c_openids (union_openid,user_openid) VALUES (?,?)",
                ("union_id", "QQ_OPENID"),
            )
        headers = self.bearer(await self.get_token())

        async def call(name, arguments, status=200):
            response = await self.client.post(
                self.root + "/call",
                headers=headers,
                json={"name": name, "arguments": arguments},
            )
            self.assertEqual(response.status, status, await response.text())
            return (await response.json()).get("result")

        image = base64.b64encode(b"\x89PNG\r\n\x1a\nmock-png").decode()
        result = await call(
            "send_qq_image",
            {
                "appid": "bot_1",
                "target_type": "private",
                "target_id": "union_id",
                "text": "caption",
                "image": image,
            },
        )
        self.assertEqual(result["message_id"], "image_msg")
        args = {
            "appid": "bot_1",
            "chat_type": "user",
            "chat_id": "union_id",
            "message_id": "image_msg",
        }
        self.assertIn(
            "caption", (await call("get_qq_message", args))["message"]["content"]
        )
        await call("recall_qq_message", args, 502)
        self.assertFalse((await call("get_qq_message", args))["message"]["recalled"])
        self.assertTrue((await call("recall_qq_message", args))["history_updated"])
        self.assertEqual(
            [call.args[0] for call in delete.await_args_list],
            ["/v2/users/QQ_OPENID/messages/image_msg"] * 2,
        )

    async def test_attachment_uses_inline_bytes_and_logs_sent_message(self):
        post = AsyncMock(
            side_effect=[
                (True, {"file_info": "upload_token"}),
                (True, {"id": "attachment_msg"}),
            ]
        )
        self.message_fixture(post, AsyncMock())
        headers = self.bearer(await self.get_token())
        args = {
            "appid": "bot_1",
            "target_type": "group",
            "target_id": "group_1",
            "file_type": "file",
            "content": "c2FtcGxl",
        }
        for file_name, status in (("../note.txt", 400), ("note.txt", 200)):
            response = await self.client.post(
                self.root + "/call",
                headers=headers,
                json={
                    "name": "send_qq_attachment",
                    "arguments": {**args, "file_name": file_name},
                },
            )
            self.assertEqual(response.status, status, await response.text())
        self.assertEqual(
            (await response.json())["result"]["message_id"], "attachment_msg"
        )
        self.assertEqual(post.await_count, 2)
        endpoint, payload = post.await_args_list[0].args
        self.assertEqual(endpoint, "/v2/groups/group_1/files")
        self.assertEqual(
            payload,
            {
                "srv_send_msg": False,
                "file_type": 4,
                "file_data": "c2FtcGxl",
                "file_name": "note.txt",
            },
        )
        history = await self.client.post(
            self.root + "/call",
            headers=headers,
            json={
                "name": "get_chat_history",
                "arguments": {
                    "appid": "bot_1",
                    "chat_type": "group",
                    "chat_id": "group_1",
                },
            },
        )
        self.assertEqual(history.status, 200, await history.text())
        row = (await history.json())["result"]["messages"][0]
        self.assertEqual(row["message_id"], "attachment_msg")
        self.assertIn("note.txt", row["content"])
