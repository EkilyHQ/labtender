import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import bed_check
from test_bed_check import picture


class SamplerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.device = dict(id="p", serial="A", bed_photo_opt_in="one", bed_photo_policy="studio-v1")
        self.photos = bed_check.Photos(Path(tmp.name), dict(devices=[self.device]))
        self.p = SimpleNamespace(
            info={"id": "p"}, client=SimpleNamespace(verified=True, serial="A"),
            camera=SimpleNamespace(fresh=AsyncMock(side_effect=lambda: (picture(), time.time()))),
            job_generation=1, connected=True, updated=time.time(), state_updated=time.time(),
            updated_tick=time.monotonic(), state_tick=time.monotonic(), lock=Lock(), data={})
        self.s = bed_check.Sampler(self.photos, [self.p], asyncio.Lock())
        self.addAsyncCleanup(self.s.close)

    async def tick(self, state="RUNNING", layer=3, **kwargs):
        self.p.data["gcode_state"] = state
        self.s.observe(self.p, dict(id="p", state=state, online=True, layer=layer, **kwargs))
        await asyncio.gather(*self.s.tasks.values())

    async def test_dashboard_uses_management_sampler(self):
        with patch.dict("os.environ", LABTENDER_DEMO="1"):
            import app
        from admin import management
        from fastapi import FastAPI
        dashboard = FastAPI()
        self.assertIsNone(app.bed_sampler(dashboard))
        dashboard.state.management = management(
            {"devices": []}, [], self.photos.path.parent, 8081, history=app.history)
        sampler = app.bed_sampler(dashboard)
        self.assertIsInstance(sampler, bed_check.Sampler)
        self.assertEqual(sampler.photos.path, self.photos.path)

    async def test_one_mid_print_and_three_followups(self):
        await self.tick("FINISH")
        await self.tick(layer=2)
        self.p.camera.fresh.assert_not_called()
        await self.tick()
        await self.tick("PAUSE")
        await self.tick(layer=9)
        await self.tick("FINISH")
        plan = self.s.plans["p"]
        start = plan.ended
        for seconds in [12, 16, 17, 179, 181, 891, 901, 920]:
            plan.ended = start - seconds
            await self.tick("IDLE")
        rows = self.photos.list("p")
        self.assertEqual([r["origin"] for r in reversed(rows)], ["printing","ended","after3","after15"])
        self.assertTrue(all(r["label"] == "pending" and r["source"] == "auto" and not r["labeled"] for r in rows))
        self.assertEqual(self.p.camera.fresh.call_count, 4)

    async def test_skip_disabled_calibration_and_new_print(self):
        self.device.pop("bed_photo_opt_in")
        await self.tick()
        self.device["bed_photo_opt_in"] = "two"
        await self.tick(calibration=True)
        await self.tick(layer=1)
        await self.tick("CANCELLED")
        self.s.plans["p"].ended -= 16
        self.p.job_generation += 1
        await self.tick("PREPARE")
        await self.tick("IDLE")
        self.p.camera.fresh.assert_not_called()

    async def test_consent_or_job_changed_during_capture(self):
        for i in range(2):
            async def change():
                if i == 0:
                    self.device["bed_photo_opt_in"] = "new"
                else:
                    self.p.job_generation += 1
                return picture(), time.time()
            self.p.camera.fresh.side_effect = change
            await self.tick()
        self.assertEqual(self.p.camera.fresh.call_count, 2)
        self.assertFalse(self.photos.list("p"))

    async def test_failure_timeout_and_reserve(self):
        self.p.camera.fresh.side_effect = TimeoutError()
        await self.tick()
        await self.tick("FAILED")
        self.s.plans["p"].ended -= 16
        with patch.object(bed_check,"LIMIT",50):
            await self.tick("FAILED")
        self.p.camera.fresh.assert_called_once()
        self.assertFalse(self.photos.list("p"))
