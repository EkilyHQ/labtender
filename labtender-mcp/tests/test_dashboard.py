"""Contract with Labtender's actual management routes, SQLite and simulated printers."""

import hashlib
import importlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from PIL import Image
from starlette.requests import Request

from agent_mcp.api import Dashboard, JobError, Rejected
from agent_mcp.jobs import Jobs
from agent_mcp.uploads import Upload

# Reuse the dashboard suite's fake hardware. No network transport is installed.
ROOT = Path(__file__).resolve().parents[2]
sys.path.extend([str(ROOT), str(ROOT / "tests")])
fixtures = importlib.import_module("test_new_jobs")
test_reprint = importlib.import_module("test_reprint")


def thumbnail():
    out = io.BytesIO()
    Image.new("RGB", (96, 96), "red").save(out, "PNG")
    return out.getvalue()


class DashboardContract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.board = fixtures.UploadAPI()
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        api = Dashboard(
            None,
            self.board.client.app,
            Request(
                {
                    "type": "http",
                    "headers": [(b"host", b"127.0.0.1:8081")],
                    "client": ("127.0.0.1", 42355),
                    "server": ("127.0.0.1", 8081),
                }
            ),
        )
        # Replace only the two public reads. Every write goes to the real app.
        api.device = self.status
        api.get = AsyncMock(return_value={"manage": True})
        self.jobs = Jobs(api, "print")
        self.confirm = AsyncMock(return_value=True)
        self.file = self.folder / "测试件.gcode.3mf"

    def upload(self, device, path):
        content = path.read_bytes()
        return Upload(device, path.name, content, hashlib.sha256(content).hexdigest())

    async def status(self, device):
        if device == "photo":
            return {"id": "photo", "name": "Test photo", "kind": "photo", "media": self.board.paper}
        queues = self.board.history.print_queues([device])
        return {
            "id": device,
            "kind": "3d",
            "printQueue": queues.get(device, {"revision": 0, "items": []}),
        }

    async def test_dual_queue_head_rechecks_the_physical_mapping(self):
        self.file.write_bytes(fixtures.sliced(True, extra={"Metadata/plate_2.png": thumbnail()}))
        with self.assertRaises(Rejected):
            await self.jobs.prepare("test", upload=self.upload("test", self.file))
        plan, img = await self.jobs.prepare("dual", upload=self.upload("dual", self.file))
        self.assertEqual(img, thumbnail())
        self.assertEqual(plan["model"], "Bambu Lab X2D")
        self.assertEqual(plan["plate"], 2)
        self.assertNotIn("PRIVATE", str(plan))
        self.assertNotIn("token", plan)
        self.assertEqual([x["suggested"] for x in plan["filaments"]], [0, 255])
        queued = await self.jobs.enqueue(plan["plan_id"])
        self.assertEqual(queued["position"], 1)
        self.board.internal.assert_not_called()
        self.board.other.client.publish.assert_not_called()
        plan2, img2 = await self.jobs.prepare("dual", entry=queued["entry"])
        self.assertEqual(img, img2)
        self.assertFalse(plan2["canQueue"])
        with self.assertRaises(JobError):
            await self.jobs.start(plan2["plan_id"], [255, 0], self.confirm)
        self.confirm.assert_not_called()
        receipt = await self.jobs.start(plan2["plan_id"], [0, 255], self.confirm)
        self.assertEqual(receipt["status"], "accepted")
        self.assertEqual(receipt["queue"]["items"], [])
        self.board.internal.assert_called_once()
        self.board.other.client.publish.assert_called_once()
        packet = json.loads(self.board.other.client.publish.call_args.args[1])["print"]
        self.assertEqual(packet["param"], "Metadata/plate_2.gcode")
        self.assertEqual(packet["ams_mapping"], [0, -1, -1])

    async def test_changed_spool_blocks_send_after_approval(self):
        self.file.write_bytes(fixtures.sliced())
        plan, _ = await self.jobs.prepare("test", upload=self.upload("test", self.file))
        self.assertTrue(plan["canStart"])
        self.assertEqual([x["suggested"] for x in plan["filaments"]], [0, None])
        self.board.p.data["ams"]["ams"][0]["tray"][0]["tray_uuid"] = "REPLACED"
        receipt = await self.jobs.start(plan["plan_id"], [0, 2], self.confirm)
        self.assertEqual(receipt["status"], "rejected")
        self.board.ftps.assert_not_called()
        self.board.p.client.publish.assert_not_called()

    async def test_busy_printer_and_stale_queue_revision(self):
        test_reprint.populate(self.board.history, test_reprint.archive())
        self.board.p.data["gcode_state"] = "RUNNING"
        first, _ = await self.jobs.prepare("test", record=1)
        second, _ = await self.jobs.prepare("test", record=1)
        self.assertFalse(first["canStart"])
        self.assertTrue(first["canQueue"])
        with self.assertRaises(JobError):
            await self.jobs.start(first["plan_id"], [0, 2], self.confirm)
        await self.jobs.enqueue(first["plan_id"])
        with self.assertRaisesRegex(JobError, "队列已更新"):
            await self.jobs.enqueue(second["plan_id"])
        self.assertEqual(len((await self.status("test"))["printQueue"]["items"]), 1)
        self.confirm.assert_not_called()
        self.board.p.client.publish.assert_not_called()

    async def test_photo_checks_and_media_change(self):
        picture = self.folder / "portrait.png"
        picture.write_bytes(thumbnail())
        plan, preview = await self.jobs.prepare("photo", upload=self.upload("photo", picture))
        self.assertTrue(plan["canStart"])
        self.assertFalse(plan["canQueue"])
        with Image.open(io.BytesIO(preview)) as img:
            self.assertEqual(img.size, (1200, 1800))
        self.board.state["media"] = "oe_photo_3x3in"
        result = await self.jobs.start(plan["plan_id"], [], self.confirm)
        self.assertEqual(result["status"], "rejected")
        self.board.ipp.assert_called_once()
        self.board.state["media"] = self.board.paper
        plan, _ = await self.jobs.prepare("photo", upload=self.upload("photo", picture), fit="cover")
        result = await self.jobs.start(plan["plan_id"], [], self.confirm)
        self.assertEqual((result["status"], result["job"]), ("accepted", 8))
        self.assertEqual(self.board.ipp.call_count, 4)
