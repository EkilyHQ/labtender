"""Bed checks run against isolated history and generated camera frames only."""

import asyncio
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from admin import management
from agent_mcp.api import Dashboard, JobError
from agent_mcp.service import Service
import bed_check
from camera import Camera
from print_history import History
import jobs
import reprint
from test_reprint import archive, fake_printer, populate


def picture():
    buf = io.BytesIO()
    Image.new("RGB", (1440, 900), "#629aa8").save(buf, "JPEG", exif=b"Exif\0\0PRIVATE")
    return buf.getvalue()


class FreshFrames(unittest.IsolatedAsyncioTestCase):
    async def test_live_waits_for_next_jpeg_or_h264_keyframe(self):
        for video in (False, True):
            camera = Camera(None)
            camera.worker = True
            camera.received(b"cached", video=video)
            with patch("camera.decode", side_effect=lambda b: b + b"-decoded") as decode:
                pending = asyncio.create_task(camera.fresh())
                await asyncio.sleep(0)
                self.assertFalse(pending.done())
                lower = time.time()
                camera.received(b"fresh", video=video)
                image, stamp = await asyncio.wait_for(pending, 2)
                self.assertGreaterEqual(stamp, lower)
                self.assertEqual(image, b"fresh-decoded" if video else b"fresh")
                self.assertEqual(decode.call_count, int(video))
                self.assertIsNone(camera.waiting)
                # Reading a still must not turn an old keyframe into a new observation.
                camera.attempt = 0
                self.assertEqual((await camera.get())[1], stamp)

    async def test_still_cache_cannot_replace_a_new_frame(self):
        camera = Camera(None)
        camera.received(b"cached")
        with patch("camera.read_sample", return_value=(b"new", 42)) as read:
            self.assertEqual(await camera.fresh(), (b"new", 42))
            read.assert_called_once()
        camera.worker = True
        task = asyncio.create_task(camera.fresh())
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(camera.waiting)


class BedAPI(unittest.TestCase):
    origin = "http://127.0.0.1:8081"
    headers = {"origin": origin, "x-labtender": "manage"}
    db = "bed-samples.sqlite3"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.history = History(self.home / "history.db")
        self.addCleanup(lambda: self.history.db.close())
        populate(self.history, archive())
        self.p = fake_printer()
        self.p.client.serial = "SERIAL0001"
        self.p.camera = Mock(available=True, fresh=AsyncMock(side_effect=lambda: (picture(), time.time())))
        self.p.requested = time.time()
        self.p.stop = Mock()
        self.config = {"lan": "192.0.2.0/24", "devices": [
            dict(id="test", name="Test", model="A1", host=self.p.host,
                 serial=self.p.client.serial, code="TEST0001", enabled=True),
            dict(id="other", name="Other", model="X2D", host="192.0.2.2",
                 serial="SERIAL0002", code="TEST0002", enabled=False),
        ]}
        self.app = management(self.config, [self.p], self.home, 8081, history=self.history)
        self.client = self.enterContext(TestClient(self.app, base_url=self.origin, client=("127.0.0.1", 4000)))
        self.transfer = self.enterContext(patch("jobs.upload_copy", return_value="copy.gcode.3mf"))
        self.enterContext(patch.object(reprint.Reprints, "observe", return_value="accepted"))

    def post(self, action, **data):
        return self.client.post("/manage/" + action, json=data, headers=self.headers)

    def ok(self, action, **data):
        response = self.post(action, **data)
        self.assertIn(response.status_code, (200, 202), response.text[:240])
        return response.json()

    def devices(self):
        return self.client.get("/manage/devices").json()

    def enable(self, on=True):
        self.ok("save", id="test", version=self.devices()["version"], saveBedPhotos=on, bedPhotoPolicy="studio-v1")
        self.assertEqual([r["saveBedPhotos"] for r in self.devices()["devices"]], [on, False])

    def prepare(self):
        return self.ok("reprint/prepare", device="test", record=1)["token"]

    def inspect(self, token):
        return self.ok("reprint/bed", token=token)

    @staticmethod
    def body(token, check):
        return dict(token=token, check=check, slots=[0, 2], cleared=True, confirmed=True)

    def samples(self, device="test"):
        return self.ok("bed/list", device=device)["items"]

    def assert_idle(self):
        self.p.client.publish.assert_not_called()
        self.transfer.assert_not_called()

    def test_preparing_and_queueing_do_not_capture_or_authorize(self):
        self.enable()
        token = self.prepare()
        self.ok("reprint/queue", device="test", record=1, revision=0)
        self.assertEqual(self.post("reprint/start", token=token, slots=[0, 2], confirmed=True).status_code, 400)
        self.assertEqual(self.post("reprint/start", **self.body(token, "made-up")).status_code, 409)
        self.p.camera.fresh.assert_not_awaited()
        self.assert_idle()
        self.assertFalse((self.home / self.db).exists())

    def test_one_time_confirmation_bound_to_ticket_and_latest_image(self):
        first, other = self.prepare(), self.prepare()
        shot = self.inspect(first)
        self.assertFalse(shot["saving"])
        self.assertIn("image", shot)
        original = self.body(first, shot["check"])
        for key in ("cleared", "confirmed"):
            for value in (1, "true", False):
                self.assertEqual(self.post("reprint/start", **(original | {key: value})).status_code, 400)
        self.assertEqual(self.post("reprint/start", **(original | {"token": other})).status_code, 409)
        latest = self.inspect(first)
        self.assertEqual(self.post("reprint/start", **original).status_code, 409)
        self.assert_idle()
        body = self.body(first, latest["check"])
        self.assertEqual(self.ok("reprint/start", **body), {"status": "accepted"})
        self.assertEqual(self.post("reprint/start", **body).status_code, 409)
        self.p.client.publish.assert_called_once()
        self.assertEqual(self.samples(), [])
        self.assertFalse((self.home / self.db).exists())

    def test_negative_review_never_starts_and_cannot_be_used_later(self):
        self.enable()
        token = self.prepare()
        shot = self.inspect(token)
        self.assertEqual(self.samples(), [])
        self.assertTrue(shot["saving"])
        check = shot["check"]
        self.assertEqual(self.post("reprint/bed/label", token=token, check=check, label="clear").status_code, 400)
        self.assertTrue(self.ok("reprint/bed/label", token=token, check=check, label="occupied")["sampleSaved"])
        self.assertEqual(self.post("reprint/start", **self.body(token, check)).status_code, 409)
        row, = self.samples()
        self.assertEqual((row["label"], row["source"], row["origin"]), ("occupied", "web", "history"))
        self.assertNotIn("image", row)
        self.assertEqual(self.samples("other"), [])
        self.assertEqual(self.post("bed/photo", device="other", id=row["id"]).status_code, 404)
        img = self.ok("bed/photo", device="test", id=row["id"])["image"]
        raw = base64.b64decode(img.split(",")[1])
        self.assertNotIn(b"PRIVATE", raw)
        with Image.open(io.BytesIO(raw)) as photo:
            self.assertEqual(photo.width, 1024)
        self.assertEqual((self.home / self.db).stat().st_mode & 0o077, 0)
        self.assertEqual(self.post("bed/edit",device="test",id=row["id"],revision=row["revision"],label="pending").status_code,400)
        self.assertEqual(self.post("bed/edit",device="other",id=row["id"],revision=row["revision"],label="delete").status_code,404)
        self.enable(False)
        self.ok("bed/edit", device="test", id=row["id"], revision=row["revision"], label="clear")
        self.assertEqual(self.samples()[0]["label"], "clear")
        self.assertEqual(self.post("reprint/start", **self.body(token, check)).status_code, 409)
        self.ok("bed/edit", device="test", id=row["id"], revision=row["revision"]+1, label="delete")
        self.assertEqual(self.samples(), [])
        self.assertEqual(self.post("bed/photo", device="test", id=row["id"]).status_code, 404)
        self.assert_idle()

    def test_uncertain_frame_and_onsite_confirmation_stay_separate(self):
        self.enable()
        token = self.prepare()
        key = self.inspect(token)["check"]
        manual = self.ok("reprint/bed/label", token=token, check=key, label="uncertain")
        self.assertNotEqual(key, manual["check"])
        self.assertFalse(manual["saving"])
        self.assertEqual(self.post("reprint/start", **self.body(token, key)).status_code, 409)
        self.assert_idle()
        self.ok("reprint/start", **self.body(token, manual["check"]))
        self.assertEqual([r["label"] for r in self.samples()], ["uncertain"])

    def test_no_camera_no_cache_no_inferred_label(self):
        self.enable()
        self.p.camera.fresh.side_effect = [OSError(), (picture(), time.time() - 40), (b"bad", time.time() + 2)]
        token = self.prepare()
        for _ in range(3):
            shot = self.inspect(token)
            self.assertNotIn("image", shot)
            self.assertIsNone(shot["capturedAt"])
        self.p.camera.get.assert_not_called()
        self.assert_idle()
        self.ok("reprint/start", **self.body(token, shot["check"]))
        self.assertEqual(self.samples(), [])

    def test_expired_or_changed_printer_cannot_start(self):
        self.enable()
        token = self.prepare()
        with patch.object(bed_check, "TTL", 0):
            self.assertEqual(self.post("reprint/bed", token=token).status_code, 409)
        valid = self.inspect(token)
        with patch.object(bed_check.Check,"valid",return_value=False):
            self.assertEqual(self.post("reprint/start", **self.body(token, valid["check"])).status_code, 409)
        self.p.job_generation += 1
        self.assertEqual(self.post("reprint/start", **self.body(token,valid["check"])).status_code,409)
        self.assert_idle()
        self.assertFalse(self.samples())

    def test_pre_studio_consent_requires_new_disclosure_before_capturing(self):
        self.config["devices"][0]["bed_photo_opt_in"] = "before"
        info = self.devices()["devices"][0]
        self.assertTrue(info["legacyBedPhotos"])
        self.assertFalse(info["saveBedPhotos"])
        self.assertEqual(self.post("bed/capture", device="test").status_code, 409)
        self.assertEqual(self.post("save", id="test", version=self.devices()["version"],
                                   saveBedPhotos=True).status_code, 409)
        self.assertFalse(self.samples())
        self.enable()
        self.assertNotIn("legacyBedPhotos", self.devices()["devices"][0])
        self.assertNotEqual(self.config["devices"][0]["bed_photo_opt_in"], "before")
        self.ok("bed/capture", device="test")
        self.assertTrue(self.samples()[0]["shared"])
        self.enable(False)
        self.assertEqual(len(self.samples()), 1)

    def test_user_approval_persists_one_label_and_consent_is_not_retroactive(self):
        self.assertFalse(self.devices()["devices"][0]["saveBedPhotos"])
        self.assertEqual(self.post("save", id="test", version=self.devices()["version"], saveBedPhotos=1).status_code,400)
        self.enable()
        token = self.prepare()
        shot = self.inspect(token)
        self.enable(False)
        self.enable(True)
        result = self.ok("reprint/bed/label", token=token, check=shot["check"], label="occupied")
        self.assertNotIn("sampleSaved", result)
        self.assertEqual(self.samples(), [])
        token = self.prepare()
        body = self.body(token, self.inspect(token)["check"])
        self.assertTrue(self.ok("reprint/start", **body)["sampleSaved"])
        self.assertEqual(self.samples()[0]["label"], "clear")
        self.assertNotIn("bed_photo_opt_in", json.dumps(self.devices()))
        persisted = json.loads((self.home / "config.json").read_text())
        self.assertTrue(bed_check.Photos(self.home,persisted).consent(self.p))
        self.assertEqual(len(bed_check.Photos(self.home,persisted).list("test")), 1)

    def test_saving_failure_does_not_mask_the_actual_dispatch_receipt(self):
        self.enable()
        token = self.prepare()
        body = self.body(token, self.inspect(token)["check"])
        with patch.object(bed_check.Photos, "add", side_effect=sqlite3.OperationalError()):
            self.assertEqual(self.ok("reprint/start", **body),
                             {"status":"accepted","sampleWarning":bed_check.NOT_SAVED})
        self.p.client.publish.assert_called_once()

    def test_data_routes_require_management_origin_and_cannot_be_used_for_general_access(self):
        for path, payload in (("bed/list", {"device": "test"}), ("reprint/bed", {"token":self.prepare()})):
            url = "/manage/" + path
            self.assertNotEqual(self.client.get(url).status_code, 200)
            self.assertEqual(self.client.post(url, json=payload).status_code,403)
            self.assertEqual(self.client.post(url, headers=self.headers | {"origin": "http://wrong.test"},
                                              json=payload).status_code,403)
            response = self.post(path, **payload)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.post("bed/list", device="test", extra=True).status_code, 400)
        self.assertEqual(self.post("bed/photo", device="test", id="../image.jpg").status_code,400)
        self.assertEqual(self.post("bed/list", device="missing").status_code,404)
        self.assert_idle()

    def test_mcp_keeps_frames_on_the_node_as_pending_even_after_on_site_approval(self):
        self.enable()
        async def mcp(scope, receive, send):
            scope["labtender.mcp"] = True
            await self.app(scope, receive, send)
        with TestClient(mcp, base_url=self.origin, client=("127.0.0.1",4000)) as client:
            self.client = client
            token = self.prepare()
            shot = self.inspect(token)
            self.assertNotIn("image", shot)
            self.assertTrue(shot["capturedAt"])
            self.assertEqual(self.post("bed/list",device="test").status_code,403)
            self.ok("reprint/start", **self.body(token,shot["check"]))
        record, = bed_check.Photos(self.home,self.config).list("test")
        self.assertEqual(record["label"],"pending")
        self.assertEqual(record["source"],"mcp")
        self.assertIsNone(record["labeled"])

    def test_manual_capture_is_independent_and_only_after_device_opt_in(self):
        self.assertEqual(self.post("bed/capture", device="test").status_code, 409)
        self.p.camera.fresh.assert_not_awaited()
        self.enable()
        self.p.connected = False
        self.assertEqual(self.post("bed/capture", device="test").status_code, 409)
        self.p.connected = True
        before = self.ok("bed/capture", device="test")
        self.assertNotIn("check", before)
        row, = before["items"]
        self.assertEqual((row["label"],row["origin"]),("pending","manual"))
        self.assertIsNone(row["plate"])
        self.assertIsNone(row["bed"])
        self.ok("bed/edit", device="test", id=row["id"], revision=row["revision"], label="occupied")
        self.assertEqual(self.samples()[0]["label"],"occupied")
        with patch.object(bed_check, "LIMIT", 1):
            self.assertEqual(self.post("bed/capture",device="test").status_code,409)
        self.assertEqual(len(self.samples()), 1)
        self.enable(False)
        self.assertEqual(self.post("bed/capture", device="test").status_code, 409)
        self.assert_idle()

    def test_interrupted_capture_cannot_persist_after_opt_out(self):
        self.enable()
        async def take():
            self.config["devices"][0].pop("bed_photo_opt_in")
            return picture(),time.time()
        self.p.camera.fresh.side_effect = take
        self.assertEqual(self.post("bed/capture", device="test").status_code,409)
        self.assertFalse(self.samples())
        self.assert_idle()

    def test_removal_requires_explicit_deletion_and_rolls_back_on_config_error(self):
        self.enable()
        self.ok("bed/capture", device="test")
        request = dict(id="test", version=self.devices()["version"])
        self.assertEqual(self.post("remove", **request).status_code, 409)
        with patch("admin.persist", side_effect=OSError()):
            self.assertEqual(self.post("remove", **request, eraseBedPhotos=True).status_code, 503)
        self.assertEqual(len(self.samples()),1)
        self.ok("remove", **request, eraseBedPhotos=True)
        self.assertEqual(bed_check.Photos(self.home, self.config).list("test"), [])
        self.assert_idle()

    def test_mcp_does_not_take_a_photo_without_consent(self):
        async def mcp(scope, receive, send):
            scope["labtender.mcp"] = True
            await self.app(scope, receive, send)
        with TestClient(mcp, base_url=self.origin, client=("127.0.0.1", 4000)) as client:
            self.client = client
            token = self.prepare()
            check = self.inspect(token)
            self.assertFalse(check["saving"])
            self.assertNotIn("image", check)
            self.p.camera.fresh.assert_not_awaited()
            self.assertEqual(self.post("bed/capture",device="test").status_code,403)
            self.assert_idle()

    def test_discard_only_cancels_its_own_latest_check_and_off_allows_negative_labels(self):
        token = self.prepare()
        previous = self.inspect(token)["check"]
        current = self.inspect(token)["check"]
        self.ok("reprint/bed/discard", token=token, check=previous)
        self.assertEqual(self.ok("reprint/bed/label", token=token, check=current, label="occupied"), {})
        check = self.inspect(token)["check"]
        self.ok("reprint/bed/discard", token=token, check=check)
        self.assertEqual(self.post("reprint/start", **self.body(token,check)).status_code,409)
        self.assertEqual(self.samples(), [])
        self.assertFalse((self.home / self.db).exists())
        self.assert_idle()

    def test_no_clearance_on_another_printer_or_a_changed_queue(self):
        self.enable()
        first = self.ok("reprint/queue", device="test", record=1, revision=0)
        self.ok("reprint/queue", device="test", record=1, revision=first["revision"])
        token = self.ok("reprint/prepare", device="test", entry=1, record=1)["token"]
        self.ok("reprint/queue", device="test", revision=2, entry=2, position=0)
        self.assertEqual(self.post("reprint/bed", token=token).status_code,409)
        self.p.camera.fresh.assert_not_awaited()
        self.assert_idle()

    def mcp_server(self):
        public = FastAPI()
        public.get("/api/v1/access")(lambda: {"manage": True})

        @public.get("/api/v1/devices/test")
        def device():
            queue = self.history.print_queues(["test"]).get("test", {"revision": 0, "items": []})
            return {"id": "test", "kind": "3d", "printQueue": queue}

        request = SimpleNamespace(headers={"host": "127.0.0.1:8081"},
                                  scope={"server": ("127.0.0.1", 8081)}, client=("127.0.0.1", 4000))
        return Service(Dashboard(public, self.app, request), "print", SimpleNamespace(preflight=asyncio.Lock()))

    def test_mcp_failed_transfer_keeps_head_and_consumes_approval(self):
        queue = self.ok("reprint/queue", device="test", record=1, revision=0)
        self.transfer.side_effect = jobs.TransferError("readback", "timeout")
        ask = AsyncMock(return_value={"cleared": True, "materials": True})

        async def run():
            server = self.mcp_server()
            source = {"device": "test", "entry": queue["items"][0]["id"]}
            plan = (await server.call("prepare_job", source, ask))["structuredContent"]
            args = {"plan_id": plan["plan_id"], "slots": [0, 2]}
            start = time.monotonic()
            reply = await server.call("start_job", args, ask)
            deadline = self.transfer.call_args.kwargs["deadline"]
            self.assertGreaterEqual(deadline, start + bed_check.TTL)
            self.assertLessEqual(deadline, time.monotonic() + bed_check.TTL)
            result = reply["structuredContent"]
            self.assertEqual((result["status"], result["stage"], result["reason"]),
                             ("rejected", "readback", "timeout"))
            self.assertIs(result["sent"], False)
            self.assertIn("回读切片时连接超时", result["detail"])
            with self.assertRaises(JobError):
                await server.call("start_job", args, ask)

        asyncio.run(run())
        ask.assert_awaited_once()
        self.transfer.assert_called_once()
        self.p.client.publish.assert_not_called()
        self.assertFalse(self.history.reprint_pending("test"))
        self.assertEqual(self.history.print_queues(["test"])["test"], queue)

    def test_native_mcp_approval_through_real_management_routes(self):
        self.enable()
        async def run():
            server = self.mcp_server()
            for answer in (None, {"cleared": True}, {"cleared": False, "materials": True},
                           {"cleared": True, "materials": True}):
                async def ask(message, schema):
                    self.p.camera.fresh.assert_not_awaited()
                    self.assertEqual(set(schema["required"]), {"cleared", "materials"})
                    self.assertIn(bed_check.GUIDANCE, message)
                    self.assertIn("等待人工标注", message)
                    return answer
                preview = (await server.call("prepare_job", {"device": "test", "record": 1},
                                            ask))["structuredContent"]
                self.assertTrue(preview["saveBedPhotos"])
                self.assertNotIn("token",preview)
                args = {"plan_id":preview["plan_id"], "slots":[0,2]}
                reply = await server.call("start_job",args,ask)
                result = reply["structuredContent"]
                self.assertNotIn("check",result)
                self.assertEqual([block["type"] for block in reply["content"]], ["text"])
                if answer and answer.get("materials") and answer.get("cleared"):
                    self.assertEqual(result["status"], "accepted")
                    self.assertTrue(result["sampleSaved"])
                else:
                    self.assertEqual(result["status"], "cancelled")
                    self.p.camera.fresh.assert_not_awaited()
                    self.assert_idle()
                with self.assertRaises(JobError):
                    await server.call("start_job",args,ask)
        asyncio.run(run())
        self.p.camera.fresh.assert_awaited_once()
        self.p.client.publish.assert_called_once()
        self.assertEqual([r["label"] for r in self.samples()], ["pending"])
