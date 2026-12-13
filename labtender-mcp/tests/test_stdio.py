"""Exercise the actual SDK client, stdio subprocess, form and loopback-only HTTP boundary."""

import base64
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from PIL import Image


def picture(fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", (180, 120), "orange").save(buf, fmt)
    return buf.getvalue()


class MockBoard(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data):
        if isinstance(data, bytes):
            content = data
        else:
            content = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg" if isinstance(data, bytes) else "application/json")
        self.send_header("X-Captured-At", "1234")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        path = urlsplit(self.path).path
        printer = {
            "id": "p",
            "name": "Studio A1",
            "kind": "3d",
            "model": "A1",
            "online": True,
            "state": "IDLE",
            "task": "old",
            "serial": "private-serial",
            "materials": [],
            "printQueue": {"revision": 3, "items": [{"id": 42, "record": 7}]},
        }
        photo = {"id": "photo", "name": "Photo", "kind": "photo", "media": "na_index-4x6_4x6in"}
        data = {
            "/api/v1/overview": {"devices": [printer, photo], "timestamp": 1234},
            "/api/v1/access": {"manage": True},
            "/api/v1/devices/p": printer,
            "/api/v1/devices/photo": photo,
            "/api/v1/devices/p/snapshot": picture("JPEG"),
            "/api/v1/materials": {"items": [], "ribbons": []},
            "/api/v1/print-history": {"items": [{"id": 7, "archived": True}], "more": False},
            "/api/v1/print-history/7/archive/cover": picture(),
        }
        if path not in data:
            self.send_error(404)
        else:
            self.send(data[path])

    def do_POST(self):
        path = urlsplit(self.path).path
        if (
            self.headers.get("origin") != "http://" + self.headers["host"]
            or self.headers.get("x-labtender") != "manage"
        ):
            return self.send_error(403)
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if path == "/manage/jobs/upload":
            assert self.headers["Content-Type"] == "application/octet-stream"
            self.server.posts.append((path, body))
            if "device=photo" in self.path:
                self.send({"upload": "private-photo", "media": "na_index-4x6_4x6in"})
            else:
                self.send({"upload": "private-upload", "plates": [1, 2], "model": "A1"})
            return
        data = json.loads(body)
        self.server.posts.append((path, data))
        if path == "/manage/reprint/prepare":
            info = {
                "model": "A1",
                "token": "private-token",
                "filename": "piece.gcode.3mf",
                "printer": "Studio A1",
                "bed": "PEI",
                "nozzles": [0.4],
                "plate": data.get("plate", 1),
                "cover": True,
                "reasons": [],
                "canQueue": "entry" not in data,
                "filaments": [
                    {
                        "tool": 0,
                        "type": "PLA",
                        "suggested": 0,
                        "colorName": "玉石白",
                        "choices": [
                            {"id": 0, "label": "AMS 1 · 1", "colorName": "玉石白"},
                            {"id": 2, "label": "AMS 1 · 3", "colorName": "黑色"},
                        ],
                    }
                ],
            }
            if "upload" in data:
                info["image"] = "data:image/png;base64," + base64.b64encode(picture()).decode()
            self.send(info)
        elif path == "/manage/reprint/queue":
            self.send({"revision": 4, "items": [{"id": 43}]})
        elif path == "/manage/jobs/photo/start":
            self.send({"status": "accepted", "job": 19})
        elif path == "/manage/reprint/start":
            self.send({"status": "accepted"})
        elif path == "/manage/jobs/discard":
            self.send({"ok": True})
        else:
            self.send_error(404)


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "储物架.gcode.3mf"
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("Metadata/plate_2.gcode", ";mock")
        self.photo = self.root / "one.png"
        self.photo.write_bytes(picture())
        self.board = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), MockBoard))
        self.board.posts = []
        self.posts = self.board.posts
        self.forms = []
        self.decision = "accept"
        thread = Thread(target=self.board.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.board.shutdown)

    async def answer(self, context, params):
        self.assertLessEqual(set(params.requestedSchema), {"$schema", "type", "properties", "required"})
        self.assertEqual(
            set(params.requestedSchema["required"]), set(params.requestedSchema["properties"])
        )
        self.forms.append(params.message)
        if self.decision in ("decline", "cancel"):
            return types.ElicitResult(action=self.decision)
        content = {k: self.decision == "accept" for k in params.requestedSchema["properties"]}
        return types.ElicitResult(action="accept", content=content)

    @asynccontextmanager
    async def connect(self, mode="print", forms=True):
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-B",
                "-m",
                "labtender_mcp",
                "--url",
                f"http://127.0.0.1:{self.board.server_port}",
                "--root",
                str(self.root),
                "--mode",
                mode,
            ],
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write, elicitation_callback=self.answer if forms else None) as client,
        ):
            hello = await client.initialize()
            self.assertEqual(hello.serverInfo.name, "labtender-mcp")
            self.client = client
            yield {t.name: t for t in (await client.list_tools()).tools}

    async def call(self, name, **kwargs):
        result = await self.client.call_tool(name, kwargs)
        self.assertFalse(result.isError, str(result.content)[:480])
        self.assertNotIn("private-", str(result.structuredContent))
        self.assertNotIn("private-", result.content[0].text)
        return result.structuredContent

    async def test_read_mode_real_stdio_never_writes(self):
        async with self.connect("read") as tools:
            self.assertEqual(
                set(tools),
                {
                    "list_devices",
                    "get_device_status",
                    "get_materials",
                    "get_job_status",
                    "get_snapshot",
                    "get_print_history",
                },
            )
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools.values()))
            self.assertEqual((await self.call("list_devices"))["mode"], "read")
            self.assertEqual((await self.call("get_device_status", device="p"))["model"], "A1")
            self.assertEqual((await self.call("get_materials"))["items"], [])
            self.assertEqual((await self.call("get_materials", device="p"))["materials"], [])
            self.assertFalse(
                (await self.call("get_job_status", device="p", expected_task="new"))["matches"]
            )
            self.assertTrue((await self.call("get_print_history", device="p"))["items"][0]["archived"])
            shot = await self.client.call_tool("get_snapshot", {"device": "p"})
            self.assertEqual(shot.content[1].mimeType, "image/jpeg")
            self.assertTrue(
                (await self.client.call_tool("prepare_job", {"device": "p", "record": 7})).isError
            )
            self.assertEqual(self.posts, [])

    async def test_queue_uses_revision_and_consumes_upload(self):
        async with self.connect("queue") as tools:
            self.assertNotIn("start_job", tools)
            source = {"device": "p", "file_path": str(self.path)}
            missing = await self.client.call_tool("prepare_job", source)
            self.assertTrue(missing.isError)
            self.assertIn("plate", missing.content[0].text)
            self.assertEqual(self.posts[-1], ("/manage/jobs/discard", {"upload": "private-upload"}))
            result = await self.call("prepare_job", plate=2, **source)
            self.assertTrue(result["canQueue"])
            self.assertFalse(result["canStart"])
            self.assertEqual(result["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
            key = {"plan_id": result["plan_id"]}
            self.assertEqual((await self.call("enqueue_job", **key))["status"], "queued")
            self.assertTrue((await self.client.call_tool("enqueue_job", key)).isError)
            self.assertEqual(
                self.posts[-1],
                (
                    "/manage/reprint/queue",
                    {"revision": 3, "device": "p", "plate": 2, "upload": "private-upload"},
                ),
            )
            self.assertFalse(self.forms)
            self.assertFalse(any(p.endswith("start") for p, _ in self.posts))

    async def test_start_requires_form_queue_head_and_valid_slot(self):
        async with self.connect() as tools:
            self.assertTrue(tools["start_job"].annotations.destructiveHint)
            self.assertEqual(set(tools["start_job"].inputSchema["properties"]), {"plan_id", "slots"})
            self.assertTrue(
                (await self.client.call_tool("prepare_job", {"device": "p", "entry": 41})).isError
            )
            plan = await self.call("prepare_job", device="p", entry=42)
            self.assertEqual(self.posts[-1][1], {"device": "p", "entry": 42, "record": 7})
            self.assertFalse(plan["canQueue"])
            self.assertTrue(plan["canStart"])
            key = {"plan_id": plan["plan_id"]}
            self.assertTrue((await self.client.call_tool("start_job", dict(slots=[255], **key))).isError)
            self.assertFalse(self.forms)
            self.assertEqual((await self.call("start_job", slots=[2], **key))["status"], "accepted")
            self.assertIn("手动选择", self.forms[0])
            self.assertIn("黑色", self.forms[0])
            self.assertEqual(
                self.posts[-1],
                ("/manage/reprint/start", {"slots": [2], "confirmed": True, "token": "private-token"}),
            )
            self.assertTrue((await self.client.call_tool("start_job", dict(slots=[2], **key))).isError)
            self.assertEqual(len(self.forms), 1)

    async def test_no_client_form_never_sends(self):
        async with self.connect(forms=False):
            plan = await self.call("prepare_job", device="p", record=7)
            self.assertFalse(plan["canStart"])
            self.assertTrue(any("确认表单" in reason for reason in plan["reasons"]))
            result = await self.client.call_tool("start_job", {"plan_id": plan["plan_id"], "slots": [0]})
            self.assertTrue(result.isError)
            self.assertFalse(any(p.endswith("start") for p, _ in self.posts))

    async def test_user_can_veto_and_cannot_reuse(self):
        async with self.connect():
            for self.decision in ["decline", "cancel", "unchecked"]:
                plan = await self.call("prepare_job", device="p", file_path=str(self.path), plate=1)
                key = {"plan_id": plan["plan_id"], "slots": [0]}
                self.assertEqual((await self.call("start_job", **key))["status"], "cancelled")
                self.assertTrue((await self.client.call_tool("start_job", key)).isError)
                self.assertEqual(self.posts[-1][0], "/manage/jobs/discard")
            self.assertFalse(any(p.endswith("start") for p, _ in self.posts))

    async def test_photo_preview_and_receipt(self):
        async with self.connect():
            args = {"device": "photo", "file_path": str(self.photo), "fit": "cover"}
            result = await self.client.call_tool("prepare_job", args)
            self.assertFalse(result.isError, str(result.content[0])[:300])
            self.assertEqual(result.content[1].mimeType, "image/jpeg")
            with Image.open(io.BytesIO(self.posts[0][1])) as image:
                self.assertEqual(image.size, (1200, 1800))
            key = {"plan_id": result.structuredContent["plan_id"]}
            self.assertTrue((await self.client.call_tool("enqueue_job", key)).isError)
            self.assertTrue((await self.call("discard_job", **key))["discarded"])
            plan = await self.call("prepare_job", **args)
            self.assertEqual((await self.call("start_job", plan_id=plan["plan_id"]))["job"], 19)
            self.assertIn("居中裁切", self.forms[0])
            self.assertEqual(
                self.posts[-1],
                (
                    "/manage/jobs/photo/start",
                    {"device": "photo", "upload": "private-photo", "confirmed": True},
                ),
            )
