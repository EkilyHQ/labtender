"""Local file, permission and single-use boundaries without a network."""

import asyncio
import io
import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from labtender_mcp import connection as cli
from labtender_mcp.client import Endpoint, dashboard_url
from labtender_mcp.client import JobError as LocalError
from labtender_mcp.files import MAX_BYTES, allowed_root, read_file
from PIL import Image
from starlette.requests import Request

from agent_mcp.api import Dashboard, JobError, Rejected, device_path
from agent_mcp.jobs import Jobs, Plan
from agent_mcp.uploads import render_photo


class InputTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "allowed"
        self.root.mkdir()

    def test_dashboard_and_id(self):
        for url in [
            "https://host.local",
            "http://user@host.local",
            "file:///tmp",
            "http://192.0.2.1",
            "http://10.0.0.1/?target=192.168.1.2",
            "http://example.org",
            "http://1.1.1.1",
            "http://10.1.1.1:0",
            "http://10.1.1.1:65536",
            "http://server.local/path",
            "http://ho\nst.local:8080",
            "http://127.0.0.1#x",
            "http://127.1",
        ]:
            with self.subTest(url=url), self.assertRaises(LocalError):
                dashboard_url(url)
        for host in ("desk.local", "192.168.7.10", "172.16.0.1", "10.0.0.2", "100.64.0.1"):
            with self.assertRaises(LocalError):
                dashboard_url("http://" + host + ":8080")
        for addr in ("127.0.0.1", "localhost"):
            self.assertEqual(dashboard_url("http://" + addr + ":80"), "http://" + addr)
        for value in ["../manage", "%2E%2E", "a/other", "a?cmd=123", "..", "", "a" * 65]:
            with self.assertRaises(JobError):
                device_path(value)

    def test_file_boundary(self):
        for p in (Path("/"), Path.home(), self.root / "missing"):
            with self.assertRaises(LocalError):
                allowed_root(str(p))
        roots = (allowed_root(str(self.root)),)
        actual = self.home / "out.png"
        actual.write_bytes(b"x")
        link = self.root / "bad.png"
        link.symlink_to(actual)
        folder = self.root / "folder"
        folder.symlink_to(self.home, target_is_directory=True)
        (self.root / "empty.png").touch()
        (self.root / "x.txt").write_bytes(b"x")
        with (self.root / "large.png").open("wb") as f:
            f.truncate(MAX_BYTES + 1)
        for path in [
            actual,
            link,
            folder / "out.png",
            self.root / "../out.png",
            "relative.png",
            self.root / "empty.png",
            self.root / "x.txt",
            self.root / "large.png",
        ]:
            with self.subTest(path=path), self.assertRaises(LocalError):
                read_file(str(path), roots)
        if hasattr(os, "mkfifo"):
            fifo = self.root / "fifo.jpg"
            os.mkfifo(fifo)
            with self.assertRaises(LocalError):
                read_file(str(fifo), roots)
        invalid = self.root / "broken.3mf"
        invalid.write_bytes(b"PK\x03\x04not-valid")
        with self.assertRaises(LocalError):
            read_file(str(invalid), roots)
        with self.assertRaises(LocalError):
            read_file(str(actual), ())

    def test_photo_transparency_fit_and_orientation(self):
        def photo(mode="RGB", size=(60, 60), color="red"):
            with io.BytesIO() as b:
                Image.new(mode, size, color).save(b, "PNG")
                return b.getvalue()

        for fit in ("contain", "cover"):
            data = render_photo(photo(), "na_index-4x6_4x6in", fit)
            with Image.open(io.BytesIO(data)) as img:
                self.assertEqual((img.format, img.mode, img.size), ("JPEG", "RGB", (1200, 1800)))
                self.assertFalse(img.getexif())
                self.assertEqual(img.getpixel((600, 20))[1] > 240, fit == "contain")
                self.assertLess(img.getpixel((600, 900))[1], 10)
        for kind, canvas in (("oe_photo_3x3in", (900, 900)), ("na_index-4x6_4x6in", (1200, 1800))):
            out = render_photo(photo("RGBA", (60, 40), (0, 0, 0, 0)), kind, "cover")
            with Image.open(io.BytesIO(out)) as img:
                self.assertEqual(img.size, canvas)
                self.assertEqual(img.getpixel((10, 10)), (255, 255, 255))
        for data in [b"no", b"GIF89a", b""]:
            with self.assertRaises(JobError):
                render_photo(data, "oe_photo_3x3in", "contain")
        with self.assertRaises(JobError):
            render_photo(photo(), "unsupported", "contain")

    def test_plugin_connection_is_private_and_validated(self):
        path = self.home / "config/connection.json"
        with patch.object(cli, "connection_path", return_value=path):
            with self.assertRaises(LocalError):
                cli.read_connection()
            cli.save_connection(Endpoint("http://127.0.0.1:8080"), "queue", [self.root])
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            api, mode, roots = cli.read_connection()
            self.assertEqual((api.url, mode, roots), ("http://127.0.0.1:8080", "queue", [self.root]))
            clean = json.loads(path.read_text())
            for override in [
                {"url": "http://example.com"},
                {"roots": ["/"]},
                {"mode": "admin"},
                {"token": "not allowed"},
                {"mode": True},
            ]:
                path.write_text(json.dumps(clean | override))
                with self.assertRaises(LocalError):
                    cli.read_connection()


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = AsyncMock()
        self.api.device.return_value = {
            "id": "p",
            "kind": "3d",
            "name": "A1",
            "printQueue": {"revision": 2, "items": []},
        }
        self.api.get.return_value = {"manage": True}
        self.jobs = Jobs(self.api, "print")
        self.plan = Plan(
            {"device": "p", "record": 4},
            {
                "token": "hidden-key",
                "printer": "A1",
                "filename": "1.3mf",
                "filaments": [{"tool": 0, "type": "PLA", "choices": [{"id": 0, "label": "1"}]}],
                "plate": 1,
                "bed": "plate",
                "nozzles": [0.4],
                "canQueue": True,
                "reasons": [],
            },
            2,
            time.monotonic() + 90,
            None,
        )
        self.jobs.plans["one"] = self.plan

    async def test_transport_never_follows_redirect_or_retries(self):
        api = Dashboard(
            None,
            None,
            Request(
                {
                    "type": "http",
                    "server": ("127.0.0.1", 8080),
                    "client": ("127.0.0.1", 5001),
                    "headers": [(b"host", b"host.local")],
                }
            ),
        )
        api.exchange = AsyncMock(return_value=(307, b"", None))
        with self.assertRaises(JobError):
            await api.post("reprint/start", token="private")
        api.exchange.assert_awaited_once()
        self.assertEqual(api.exchange.await_args.args, ("POST", "/manage/reprint/start"))
        for status in [403, 409, 422]:
            api.exchange = AsyncMock(return_value=(status, b'{"detail":"refused"}', None))
            with self.assertRaises(Rejected):
                await api.get("overview")

    async def test_no_management_no_writes(self):
        self.api.get.return_value = {"manage": False}
        with self.assertRaises(JobError):
            await self.jobs.prepare("p", record=4)
        self.api.post.assert_not_awaited()
        self.api.upload.assert_not_awaited()
        with self.assertRaises(JobError):
            await self.jobs.prepare("p", record=4, entry=5)
        with self.assertRaises(JobError):
            await Jobs(self.api, "read").prepare("p", record=4)

    async def test_expiry_before_and_during_confirmation(self):
        async def stale(message, photo):
            self.plan.expires = 0
            return True

        with self.assertRaisesRegex(JobError, "过期"):
            await self.jobs.start("one", [0], stale)
        self.jobs.plans["two"] = self.plan
        with self.assertRaisesRegex(JobError, "过期"):
            await self.jobs.enqueue("two")
        self.api.post.assert_not_awaited()

    async def test_concurrent_queue_and_start_only_submit_once(self):
        first = asyncio.Event()

        async def approve(message, photo):
            first.set()
            await asyncio.sleep(0)
            return True

        self.api.post.side_effect = [{"check": "check-1"}, {"status": "started"}]
        task = asyncio.create_task(self.jobs.start("one", [0], approve))
        await asyncio.wait_for(first.wait(), timeout=1)
        with self.assertRaises(JobError):
            await self.jobs.enqueue("one")
        with self.assertRaises(JobError):
            await self.jobs.start("one", [0], approve)
        self.assertEqual((await task)["status"], "started")
        self.assertEqual(self.api.post.await_count, 2)
        self.api.post.assert_awaited_with(
            "reprint/start", token="hidden-key", slots=[0], check="check-1", cleared=True, confirmed=True
        )

    async def test_refused_upload_releases_file_once(self):
        self.plan.source = {"device": "p", "upload": "temporary", "plate": 1}
        self.api.post.side_effect = [Rejected("耗材已变化"), {"ok": True}]
        result = await self.jobs.start("one", [0], AsyncMock(return_value=True))
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.api.post.await_count, 2)
        self.api.post.assert_awaited_with("jobs/discard", upload="temporary")

    async def test_uncertain_receipt_preserves_queue_review(self):
        self.api.post.side_effect = [{"check": "check-1"}, {"status": "uncertain", "queueError": True, "token": "private"}]
        result = await self.jobs.start("one", [0], AsyncMock(return_value=True))
        self.assertEqual(result["status"], "uncertain")
        self.assertTrue(result["queueError"])
        self.assertIn("勿重发", result["detail"])
        self.assertNotIn("token", result)
        self.assertEqual(self.api.post.await_count, 2)

    async def test_conflict_and_unknown_reply_are_terminal(self):
        confirm = AsyncMock(return_value=True)
        for error, expected in (
            (Rejected("耗材已变化"), "rejected"),
            (JobError("响应超时"), "uncertain"),
        ):
            self.jobs.plans["one"] = self.plan
            self.api.post.side_effect = [{"check": "check-1"}, error]
            result = await self.jobs.start("one", [0], confirm)
            self.assertEqual(result["status"], expected)
            with self.assertRaises(JobError):
                await self.jobs.start("one", [0], confirm)
        self.assertEqual(self.api.post.await_count, 4)
        self.jobs.plans["two"] = self.plan
        self.api.post.side_effect = Rejected("队列已更新")
        with self.assertRaisesRegex(JobError, "勿自动重试"):
            await self.jobs.enqueue("two")
        with self.assertRaises(JobError):
            await self.jobs.enqueue("two")
        self.assertEqual(self.api.post.await_count, 5)
