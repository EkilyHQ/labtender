"""Bed illumination with simulated MQTT reports, synthetic frames and isolated data."""
import asyncio
import io
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

import bed_check
import test_bed_check
from test_reprint import fake_printer


def lights(p, mode="off"):
    p.switch_next = {}
    report = {"node": "chamber_light", "mode": mode}
    p.data["lights_report"] = [report]
    events = []

    def send(topic, payload, **options):
        command = json.loads(payload)["system"]
        assert command["command"] == "ledctrl" and command["led_node"] == "chamber_light"
        events.append(command["led_mode"])
        report["mode"] = command["led_mode"]
        return SimpleNamespace(rc=0)

    p.client.publish.side_effect = send
    return events


class LightCapture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = fake_printer()
        self.events = lights(self.p)
        self.frame = test_bed_check.picture()
        self.shot = bed_check.Check(time.monotonic() + 90)
        self.p.camera = SimpleNamespace(fresh=AsyncMock(side_effect=self.fresh))

    def fresh(self):
        self.events.append("frame")
        return self.frame, time.time()

    async def test_wait_for_report_then_settle(self):
        report = self.p.data["lights_report"][0]
        send = self.p.client.publish.side_effect

        def delayed(*args, **kwargs):
            result = send(*args, **kwargs)
            if report["mode"] == "on":
                report["mode"] = "off"
                asyncio.get_running_loop().call_later(0.15, report.update, {"mode": "on"})
            return result

        self.p.client.publish.side_effect = delayed
        start = time.time()
        await self.shot.capture(self.p)
        self.assertGreaterEqual(self.shot.captured - start, 1.15)
        self.assertEqual(self.events, ["on", "frame", "off"])
        self.assertTrue(self.shot.image)

    async def test_leave_on_flashing_unknown_and_stale_untouched(self):
        for mode in ("on", "flashing", None, "off"):
            self.p.data["lights_report"][0]["mode"] = mode
            if mode == "off":
                self.p.updated = 0
            await self.shot.capture(self.p)
        self.p.client.publish.assert_not_called()
        self.assertEqual(self.events, ["frame"] * 4)

    async def test_manual_change_wins(self):
        def manual():
            self.assertTrue(self.p.set_chamber_light(False))
            self.p.switch_next.clear()
            self.assertTrue(self.p.set_chamber_light(True))
            return self.fresh()
        self.p.camera.fresh.side_effect = manual
        await self.shot.capture(self.p)
        self.assertEqual(self.events, ["on", "off", "on", "frame"])

    async def test_immediate_retake_serializes_both_lighting_cycles(self):
        photos = bed_check.Photos(None, {"devices": []})
        second = bed_check.Check(time.monotonic() + 90)
        await photos.capture(self.p, self.shot)
        await photos.capture(self.p, second)
        self.assertEqual(self.events, ["on", "frame", "off"] * 2)
        self.assertGreater(second.captured, self.shot.captured)

    async def test_failed_activation_never_sends_off(self):
        self.p.client.publish.side_effect = None
        self.p.client.publish.return_value.rc = 4
        await self.shot.capture(self.p)
        self.p.client.publish.assert_called_once()
        self.assertEqual(self.events, ["frame"])

    async def test_camera_failure(self):
        self.p.camera.fresh.side_effect = TimeoutError()
        await self.shot.capture(self.p)
        self.assertIsNone(self.shot.image)
        self.assertEqual(self.events, ["on", "off"])

    async def test_cancellation_during_exposure_restores_after_rate_limit(self):
        task = asyncio.create_task(self.shot.capture(self.p))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.events, ["on", "off"])

    async def test_dark_frame_retries_once_and_never_saves_black(self):
        buf = io.BytesIO()
        Image.new("RGB", (300, 300), "#090909").save(buf, "JPEG")
        self.frame = buf.getvalue()
        await self.shot.capture(self.p)
        self.assertEqual(self.events, ["on", "frame", "frame", "off"])
        self.assertIsNone(self.shot.image)
        self.assertIsNone(self.shot.captured)

    async def test_late_report_during_cleanup(self):
        send = self.p.client.publish.side_effect
        report = self.p.data["lights_report"][0]

        def delayed(*args, **kwargs):
            result = send(*args, **kwargs)
            if report["mode"] == "on":
                report["mode"] = "off"
                asyncio.get_running_loop().call_later(.25, report.update, {"mode": "on"})
            return result

        self.p.client.publish.side_effect = delayed
        with patch.object(bed_check, "LIGHT_WAIT", .1):
            await self.shot.capture(self.p)
        self.assertEqual(self.events, ["on", "off"])
        self.assertIsNone(self.shot.image)


class CaptureRoutes(unittest.TestCase):
    def test_manual_preflight_and_automatic_share_illumination(self):
        api = test_bed_check.BedAPI()
        self.addCleanup(api.doCleanups)
        api.setUp()
        api.enable()
        p = api.p
        events = lights(p)
        api.ok("bed/capture", device="test")
        self.assertEqual(events, ["on", "off"])
        p.switch_next.clear()
        self.assertIn("image", api.inspect(api.prepare()))
        self.assertEqual(events, ["on", "off"] * 2)
        p.switch_next.clear()
        p.data["gcode_state"] = "RUNNING"

        async def sample():
            sampler = api.app.state.bed_sampler
            sampler.observe(p, dict(id="test", state="RUNNING", online=True, layer=3))
            await asyncio.gather(*sampler.tasks.values())

        api.client.portal.call(sample)
        self.assertEqual(events, ["on", "off"] * 3)
        self.assertEqual({s["source"] for s in api.samples()}, {"web", "auto"})
        api.transfer.assert_not_called()
