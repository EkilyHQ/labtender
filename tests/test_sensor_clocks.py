"""A recent local wall clock value alone cannot prove a recent hardware reply."""

import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from bed_check import Check
from camera import Camera
from json_device import JsonDevice
from photo import Photo
from reprint import Reprints
from studio_devices import fresh
from studio_tasks import Tasks
from test_reprint import fake_printer


class SensorClocks(unittest.TestCase):
    def test_independent_receipt_fields_require_new_evidence_after_rollback(self):
        p = fake_printer()
        p.subscribed(p.client, None, 0, [], None)
        light = [dict(node="chamber_light", mode="on")]
        row = dict(action="light", target=True, checked=80, consumed=85)

        def send(**fields):
            p.receive(None, None, SimpleNamespace(payload=json.dumps(dict(print=fields))))

        with patch("time.time", return_value=100) as clock:
            send(gcode_state="RUNNING", lights_report=light, home_flag=3 << 17,
                 spd_lvl=2, subtask_name="same")
            self.assertTrue(Tasks.matches(p, row))
            clock.return_value = 90
            send(gcode_state="RUNNING")
            self.assertFalse(Tasks.matches(p, row))
            for field in ("start", "speed", "sound", "light"):
                self.assertEqual(p.studio_observed[field], 0)
            send(lights_report=light)
            self.assertTrue(Tasks.matches(p, row))
            self.assertEqual(p.studio_observed["start"], 0)
            p._field_ticks["light"] -= 46
            send(nozzle_temper=28)
            self.assertFalse(Tasks.matches(p, row))
            send(gcode_state="RUNNING", lights_report=light)
            self.assertTrue(Tasks.matches(p, row))

    def test_mqtt_receipt_precedes_waiting_for_printer_lock(self):
        p = fake_printer()
        p.subscribed(p.client, None, 0, [], None)
        packet = SimpleNamespace(payload=json.dumps(dict(print=dict(gcode_state="IDLE"))))
        acquired = []

        class Lock:
            def __enter__(self):
                acquired.append(time.monotonic())

            def __exit__(self, *args):
                pass

        with patch.object(p, "lock", Lock()):
            p.receive(None, None, packet)
        self.assertLessEqual(p.state_tick, acquired[0])

    def test_partial_mqtt_report_cannot_renew_state_after_clock_rollback(self):
        p = fake_printer()
        p.subscribed(p.client, None, 0, [], None)

        def send(**fields):
            p.receive(None, None, SimpleNamespace(payload=json.dumps(dict(print=fields))))

        send(gcode_state="IDLE", lights_report=[dict(node="chamber_light", mode="on")])
        self.assertTrue(p.snapshot()["online"])
        with patch("time.time", return_value=p.updated - 3600):
            self.assertFalse(p.snapshot()["online"])
            # A clock correction requests a status refresh, never a control.
            p.client.publish.reset_mock()
            self.assertFalse(p.set_chamber_light(False))
            p.client.publish.assert_not_called()
        # Even if the wall clock agrees again, the original state is too old.
        p.state_tick -= 60
        send(nozzle_temper=28)
        self.assertFalse(p.snapshot()["online"])
        self.assertFalse(p.set_chamber_light(False))
        send(gcode_state="IDLE")
        self.assertTrue(p.snapshot()["online"])
        p.subscribed(p.client, None, 0, [], None)
        send(nozzle_temper=29)
        self.assertFalse(p.snapshot()["online"])

    def test_ipp_clock_starts_at_status_receipt_before_job_query(self):
        p = Photo(dict(id="photo", name="test", host="192.0.2.1",
                       ipp_uuid="16d380bd-095d-48a0-bc13-60390d331974"), dict(jobs=True, interval=10))
        p.read_status = Mock(return_value=(dict(state="IDLE"), p.ipp_uuid, {}))
        profile = dict(ipp_uuid=p.ipp_uuid)
        clock = Mock()
        clock.time.return_value = time.time()
        clock.monotonic.return_value = time.monotonic()
        stamp = clock.time.return_value

        def jobs(_):
            clock.time.return_value += 120
            p.ending.set()
            return []

        with patch("photo.time", clock), patch("photo.query_jobs", jobs), patch.object(
                p.ending, "wait", side_effect=lambda _: p.ending.set()):
            p.poll()
        self.assertEqual(p.snapshot()["updated"], stamp)
        self.assertTrue(fresh(p, profile))
        with patch("time.time", return_value=stamp - 3600):
            self.assertFalse(fresh(p, profile))
        p.updated_tick -= 2 * p.options["interval"] + 10
        self.assertFalse(fresh(p, profile))


class SensorAsyncClocks(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_and_bed_recheck_after_await(self):
        with patch.dict("os.environ", LABTENDER_DEMO="1"):
            import app
        p = fake_printer()
        p.requested = time.time()

        async def delayed(manual):
            p.state_tick -= 60
            return b"frame", time.time()

        p.camera = SimpleNamespace(get=delayed)
        with patch.object(app, "printers", [p]), self.assertRaises(HTTPException) as rejection:
            await app.snapshot("test")
        self.assertEqual(rejection.exception.status_code, 503)
        shot = Check(time.monotonic() + 90)
        with patch("time.time", return_value=100) as wall:
            def decode(_):
                wall.return_value = 90
                return b"decoded"
            camera = SimpleNamespace(fresh=AsyncMock(return_value=(b"original", 100)))
            with patch("bed_check.jpeg", decode):
                await shot.capture(SimpleNamespace(camera=camera))
        self.assertIsNone(shot.image)
        self.assertIsNone(shot.captured)

    async def test_preflight_requires_new_verified_state_on_original_printer(self):
        for case in ("old", "future", "replaced", "reconnect", "unverified", "fresh"):
            with self.subTest(case=case):
                p = fake_printer()
                p.state_tick -= 7
                ticket = SimpleNamespace(printer=p)
                service = Reprints.__new__(Reprints)
                service.printers, service.recheck = [p], Mock()

                def report():
                    p.updated_tick = time.monotonic()
                    p.updated = p.state_updated = time.time()
                    if case != "old":
                        p.state_tick = p.updated_tick
                    if case == "future":
                        p.state_updated += 3600
                    elif case == "reconnect":
                        p.job_generation += 1
                    elif case == "replaced":
                        service.printers[:] = [fake_printer()]
                    elif case == "unverified":
                        p.client.verified = False

                with patch.object(p, "refresh", side_effect=report) as ask, patch("asyncio.sleep", AsyncMock()):
                    call = service.refresh_if_needed(ticket, "test", {}, None)
                    if case == "fresh":
                        await call
                        self.assertEqual(service.recheck.call_count, 2)
                    else:
                        with self.assertRaises(HTTPException):
                            await call
                ask.assert_called_once()
                p.client.publish.assert_not_called()

    async def test_old_matching_job_is_not_a_start_receipt(self):
        p = fake_printer()
        p.data.update(gcode_state="RUNNING", subtask_name="same")
        receipt = dict(status="sent", sent_tick=p.state_tick + 1)
        with patch("asyncio.sleep", AsyncMock()):
            self.assertEqual(await Reprints.observe(p, receipt, "same"), "uncertain")
            receipt["sent_tick"] -= 2
            p.updated += 3600
            self.assertEqual(await Reprints.observe(p, receipt, "same"), "uncertain")
            receipt["status"] = "accepted"
            self.assertEqual(await Reprints.observe(p, receipt, "same"), "accepted")

    async def test_json_future_and_expired_samples_are_not_live(self):
        sensor = JsonDevice(dict(id="t", name="Test", host="192.0.2.1", port=80, path="/"), None,
                            dict(interval=10, metrics=[dict(path="t", label="T", unit="C")]))
        with patch("json_device.fetch_document", return_value=dict(t=23)):
            task = asyncio.create_task(sensor.poll())
            try:
                await asyncio.wait_for(sensor.ready.wait(), 1)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(sensor.snapshot()["online"])
        with patch("time.time", return_value=sensor.updated - 60):
            self.assertFalse(sensor.snapshot()["online"])
        sensor.updated_tick -= 20
        self.assertFalse(sensor.snapshot()["online"])

    async def test_cached_camera_frame_keeps_original_receipt(self):
        c = Camera(None)
        c.worker = True
        c.received(b"image")
        with patch("time.time", return_value=c.timestamp - 3600), self.assertRaises(OSError):
            await c.get()
        c.frame_tick -= 16
        with self.assertRaises(OSError):
            await c.get()
        c.received(b"key", video=True)
        c.key_tick -= 16
        c.attempt = 0
        with patch("camera.decode") as decode, self.assertRaises(OSError):
            await c.get()
        decode.assert_not_called()
        c.received(b"next", video=True)
        c.attempt = 0
        with patch("camera.decode", return_value=b"fresh"):
            self.assertEqual(await c.get(), (b"fresh", c.key_time))
