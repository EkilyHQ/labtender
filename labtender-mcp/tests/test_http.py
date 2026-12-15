"""Pi HTTP contract, including a stock SDK client without any local plugin."""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from urllib.parse import quote

import httpx
from labtender_mcp.bridge import Bridge
from labtender_mcp.client import Endpoint, Expired, JobError
from labtender_mcp.stdio import Session
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from starlette.requests import Request
from starlette.responses import JSONResponse
from test_stdio import MockBoard, picture

from agent_mcp.api import Dashboard


class HTTPTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.board = self.enterContext(MockBoard())
        self.url = self.board.url + "/mcp"
        self.forms = []

    async def answer(self, ctx, params):
        self.forms.append(params.message)
        return types.ElicitResult(action="accept", content={"cleared": True, "materials": True})

    @asynccontextmanager
    async def connect(self, mode="read"):
        headers = {"X-Labtender-Mode": mode} if mode != "read" else {}
        async with (
            httpx.AsyncClient(headers=headers, trust_env=False, timeout=6) as c,
            streamable_http_client(self.url, http_client=c) as (read, write, session_id),
            ClientSession(read, write, elicitation_callback=self.answer) as session,
        ):
            hello = await session.initialize()
            self.assertEqual(hello.serverInfo.name, "labtender-mcp")
            self.assertTrue(session_id())
            yield session, session_id(), c

    def upload_headers(self, sid, data, name="照片.png"):
        return {
            "Mcp-Session-Id": sid,
            "Content-Type": "application/octet-stream",
            "X-Labtender-Filename": quote(name, safe=""),
            "X-Labtender-Device": "photo",
            "X-Labtender-Sha256": hashlib.sha256(data).hexdigest(),
        }

    async def test_stock_clients_isolated_tools_plans_and_approval(self):
        async with (
            self.connect("print") as (writer, _, _),
            self.connect() as (reader, _, _),
            self.connect("queue") as (queue, _, _),
        ):
            catalogs = await asyncio.gather(*(client.list_tools() for client in [writer, reader, queue]))
            self.assertEqual([len(r.tools) for r in catalogs], [14, 6, 13])
            tools = {t.name: t for t in catalogs[0].tools}
            self.assertNotIn("configure_labtender", tools)
            schema = tools["prepare_job"].inputSchema["properties"]
            self.assertIn("upload_id", schema)
            self.assertNotIn("file_path", schema)
            self.assertEqual(
                (await reader.call_tool("list_devices", {})).structuredContent["mode"], "read"
            )
            self.assertTrue((await reader.call_tool("prepare_job", {"device": "p", "record": 7})).isError)
            self.assertTrue(
                (
                    await writer.call_tool("prepare_job", {"device": "p", "file_path": "/etc/passwd"})
                ).isError
            )
            self.assertEqual(self.board.posts, [])
            plan = (await writer.call_tool("prepare_job", {"device": "p", "record": 7})).structuredContent
            key = {"plan_id": plan["plan_id"]}
            self.assertTrue((await queue.call_tool("enqueue_job", key)).isError)
            self.assertTrue(
                (await writer.call_tool("start_job", dict(key, slots=[0], confirmed=True))).isError
            )
            self.assertFalse(self.forms)
            receipt = await writer.call_tool("start_job", dict(key, slots=[0]))
            self.assertEqual(receipt.structuredContent["status"], "accepted")
            self.assertIn("玉石白", self.forms[0])
            self.assertTrue((await writer.call_tool("start_job", dict(key, slots=[0]))).isError)
            self.assertEqual(len(self.forms), 1)
            self.assertEqual(
                [p for p, _ in self.board.posts], ["/manage/reprint/prepare", "/manage/reprint/bed", "/manage/reprint/start"]
            )

    async def test_origin_mode_session_and_revalidation(self):
        async with self.connect() as (session, sid, c):
            body = {"jsonrpc": "2.0", "method": "tools/list", "id": 6}
            headers = {"Mcp-Session-Id": sid, "Accept": "application/json, text/event-stream"}
            for extra, status in [
                ({"Origin": "http://unrelated.example"}, 403),
                ({"Origin": "null"}, 403),
                ({"Sec-Fetch-Site": "cross-site"}, 403),
                ({"X-Labtender-Mode": "print"}, 404),
                ({"X-Labtender-Mode": "admin"}, 403),
                ({"Host": "other.local:8080"}, 404),
                ({"Mcp-Session-Id": "expired"}, 404),
            ]:
                result = await c.post(self.url, json=body, headers=headers | extra)
                self.assertEqual(result.status_code, status)
            self.assertEqual(
                (
                    await c.post(
                        self.url + "/uploads", headers=self.upload_headers(sid, b"x"), content=b"x"
                    )
                ).status_code,
                403,
            )
            self.assertEqual(
                (
                    await c.post(self.url, json=body | {"params": {"x": "x" * 66000}}, headers=headers)
                ).status_code,
                413,
            )
            self.assertEqual(len((await session.list_tools()).tools), 6)
        async with self.connect("print") as (writer, sid, c):
            await writer.list_tools()
            self.board.manage = False
            response = await c.post(self.url, json=body, headers={"Mcp-Session-Id": sid})
            self.assertEqual(response.status_code, 403)
            self.board.manage = True
        self.assertFalse(self.board.posts)

    async def test_binary_upload_bound_to_device_and_session_used_once(self):
        async with self.connect("queue") as (owner, sid, c), self.connect("queue") as (other, _, _):
            data = picture()
            endpoint = self.url + "/uploads"
            headers = self.upload_headers(sid, data)
            for bad in [
                self.upload_headers(sid, data, "../file.png"),
                self.upload_headers(sid, data, "file.pdf"),
                self.upload_headers(sid, b"other"),
            ]:
                self.assertEqual((await c.post(endpoint, headers=bad, content=data)).status_code, 400)
            result = await c.post(endpoint, headers=headers, content=data)
            self.assertEqual(result.status_code, 200)
            self.assertEqual((await c.post(endpoint, headers=headers, content=data)).status_code, 409)
            self.assertEqual(set(result.json()), {"upload_id"})
            args = {"device": "photo", **result.json()}
            self.assertTrue((await other.call_tool("prepare_job", args)).isError)
            self.assertTrue((await owner.call_tool("prepare_job", dict(args, device="p"))).isError)
            self.assertFalse(self.board.posts)
            result = await owner.call_tool("prepare_job", args)
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["sha256"], hashlib.sha256(data).hexdigest())
            self.assertFalse(result.structuredContent["canStart"])
            self.assertTrue((await owner.call_tool("prepare_job", args)).isError)
            self.assertEqual(len(self.board.posts), 1)
        for _ in range(30):
            if len(self.board.posts) > 1:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.board.posts[-1][0], "/manage/jobs/discard")
        self.assertFalse(self.board.gateway.uploads.pending)

    async def test_previous_bridge_can_still_queue_and_new_edits_are_destructive(self):
        with patch("labtender_mcp.client.__version__", "0.4.0"):
            bridge = Bridge((Endpoint(self.board.url), "queue", []))
            try:
                tools = {spec["name"] for spec in await bridge.tools()}
                self.assertIn("enqueue_job", tools)
                self.assertNotIn("remove_queue_item", tools)
            finally:
                await bridge.close()
        async with self.connect("queue") as (queue, _, _):
            tools = {t.name:t for t in (await queue.list_tools()).tools}
            for name in ("remove_queue_item", "reorder_queue", "replace_queue_item", "move_queue_item"):
                self.assertTrue(tools[name].annotations.destructiveHint)
                self.assertFalse(tools[name].annotations.readOnlyHint)
                self.assertTrue((await queue.call_tool(name, dict(device="p"))).isError)
            self.assertFalse(self.board.posts)

    async def test_expired_read_reconnects_but_write_is_not_replayed(self):
        peer = Endpoint(self.board.url)
        bridge = Bridge((peer, "print", []))
        self.addAsyncCleanup(bridge.close)
        await bridge.tools(forms=True)

        async def expire():
            async with httpx.AsyncClient(trust_env=False) as c:
                response = await c.delete(
                    self.url, headers={"Mcp-Session-Id": peer.sid, "X-Labtender-Mode": "print"}
                )
                self.assertIn(response.status_code, (200, 204))

        initial = peer.sid
        await expire()
        devices = await bridge.call("list_devices", {}, self.answer)
        self.assertEqual(len(devices["structuredContent"]["devices"]), 2)
        self.assertNotEqual(peer.sid, initial)
        plan = (await bridge.call("prepare_job", {"device": "p", "record": 7}, self.answer))[
            "structuredContent"
        ]
        await expire()
        with self.assertRaises(Expired):
            await bridge.call("start_job", {"plan_id": plan["plan_id"], "slots": [0]}, self.answer)
        self.assertIsNone(peer.sid)
        self.assertFalse(self.forms)
        self.assertEqual([p for p, _ in self.board.posts], ["/manage/reprint/prepare"])

    async def test_idle_session_reconnects_before_first_upload(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        path = root / "照片.png"
        path.write_bytes(picture())
        peer = Endpoint(self.board.url)
        bridge = Bridge((peer, "queue", [root]))
        self.addAsyncCleanup(bridge.close)
        await bridge.tools()
        old = peer.sid
        async with httpx.AsyncClient(trust_env=False) as c:
            response = await c.delete(self.url, headers={"Mcp-Session-Id": old, "X-Labtender-Mode": "queue"})
            self.assertIn(response.status_code, (200, 204))
        with patch.object(peer, "upload", wraps=peer.upload) as upload:
            args = {"device": "photo", "file_path": str(path)}
            result = await bridge.call("prepare_job", args, None)
            self.assertFalse(result["isError"])
            self.assertNotEqual(peer.sid, old)
            self.assertEqual(upload.await_count, 1)
            self.assertEqual(len(self.board.posts), 1)

    async def test_tools_changed_after_reconnection(self):
        bridge = Bridge((Endpoint(self.board.url), "queue", []))
        self.addAsyncCleanup(bridge.close)
        session = Session(bridge)
        session.version = "2025-11-25"
        self.board.manage = False
        with patch("labtender_mcp.stdio.send") as send:
            await session.dispatch({"jsonrpc": "2.0", "method": "tools/list", "id": 1})
            self.assertEqual(session.listed, {"list_devices"})
            self.board.manage = True
            await session.call(2, {"name": "list_devices"})
            send.assert_any_call(method="notifications/tools/list_changed")
            await session.dispatch({"jsonrpc": "2.0", "method": "tools/list", "id": 3})
            self.assertIn("prepare_job", session.listed)
            self.assertNotIn("start_job", session.listed)

    async def test_loss_after_approval_never_retries(self):
        peer = Endpoint(self.board.url)
        bridge = Bridge((peer, "print", []))
        self.addAsyncCleanup(bridge.close)
        plan = (await bridge.call("prepare_job", {"device": "p", "record": 7}, self.answer))[
            "structuredContent"
        ]
        real = peer.notify

        async def lost(**data):
            await real(**data)
            raise JobError("connection lost")

        async def approve(message, schema):
            return {"cleared": True, "materials": True}

        args = {"plan_id": plan["plan_id"], "slots": [0]}
        with patch.object(peer, "notify", side_effect=lost) as notify:
            with self.assertRaisesRegex(JobError, "勿自动重试"):
                await bridge.call("start_job", args, approve)
            self.assertEqual(notify.await_count, 1)
        self.assertTrue((await bridge.call("start_job", args, approve))["isError"])
        self.assertLessEqual(sum(p.endswith("start") for p, _ in self.board.posts), 1)

    async def test_in_process_routes_use_real_peer_not_loopback(self):
        async def echo(scope, receive, send):
            reply = JSONResponse(
                {
                    "client": scope["client"][0],
                    "server": scope["server"],
                    "host": Request(scope).headers["host"],
                }
            )
            await reply(scope, receive, send)

        req = Request(
            {
                "type": "http",
                "headers": [(b"host", b"lab.local:8080")],
                "client": ("192.0.2.15", 51200),
                "server": ("192.0.2.2", 8080),
            }
        )
        api = Dashboard(echo, echo, req)
        expected = {"client": "192.0.2.15", "server": ["192.0.2.2", 8080], "host": "lab.local:8080"}
        self.assertEqual(await api.get("access"), expected)
        self.assertEqual(await api.post("jobs/discard", upload="fixture"), expected)
