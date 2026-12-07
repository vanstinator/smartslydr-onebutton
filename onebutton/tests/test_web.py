"""Exercise the actual HTTP routes when aiohttp is installed."""

import importlib.util
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

HAVE_AIOHTTP = importlib.util.find_spec("aiohttp") is not None
if HAVE_AIOHTTP:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from main import web_app


@unittest.skipUnless(HAVE_AIOHTTP, "Install requirements.txt to run HTTP tests")
class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.controller = SimpleNamespace(status=lambda: {"paired": True},
                                          command=AsyncMock(return_value={"controller_accepted": True}))
        self.app = web_app(self.controller)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_ingress_page_and_status(self):
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        self.assertIn("Press button", await response.text())
        response = await self.client.get("/api/status")
        self.assertEqual(await response.json(), {"paired": True})
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_press_route_dispatches_once(self):
        response = await self.client.post("/api/press", json={})
        self.assertEqual(response.status, 200)
        self.controller.command.assert_awaited_once_with("press")

    async def test_non_json_post_never_sends_press(self):
        response = await self.client.post("/api/press", data="press")
        self.assertEqual(response.status, 415)
        self.controller.command.assert_not_awaited()

    async def test_controller_failure_is_reported_to_user(self):
        self.controller.command.side_effect = RuntimeError("Pairing is incomplete.")
        response = await self.client.post("/api/press", json={})
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["error"], "Pairing is incomplete.")

    async def test_lan_client_cannot_bypass_ingress(self):
        middleware = self.app.middlewares[0]
        request = SimpleNamespace(remote="192.168.1.20", method="POST", content_type="application/json")
        handler = AsyncMock()
        with self.assertRaises(web.HTTPForbidden):
            await middleware(request, handler)
        handler.assert_not_awaited()
