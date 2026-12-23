"""Real portable analysis and training, with only synthetic artifacts."""
import asyncio
import time
from unittest.mock import patch

import bed_ai
import bed_check
import bed_model
import filament_analysis
import studio_workloads
from test_bed_ai import image
from test_compute import METRICS
from test_studio_devices import StudioLab
from test_studio_report import record


class PortableWork(StudioLab):
    async def prepare(self, plugin):
        self.enterContext(patch("compute.resources", return_value=METRICS))
        self.enterContext(patch("compute.POLL", 0.01))
        a, b, c = await self.devices()
        for center in (a, b, c):
            plugins = center.room.plugins
            plugins.training_blocked = plugins.analysis_blocked = lambda: False
            self.addAsyncCleanup(plugins.close)
        async with self.hosts["b"].browser() as client:
            r = await client.post("/manage/plugins", json=dict(id=plugin, action="enable"))
            self.assertEqual(r.status_code, 200, r.text)
        await self.poll("abc")
        return a, b, c

    async def finish_without_source(self, uid, a, b, c):
        await b.content.tick()
        await c.content.tick()
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        await self.converge("bc", 1)
        self.assertIn(b.me, b.work.candidates(b.work.get(uid)))
        await c.work.assign(uid, b.me)
        await b.work.tick()
        task = b.work.active[uid]
        await asyncio.wait_for(task.runner, 8)
        self.assertEqual(task.phase, "ready", task.message)
        await b.work.tick()
        await c.content.tick()
        row = c.work.get(uid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["count"], 1)
        self.assertEqual(row["result"]["sha"], task.result["sha256"])
        async with self.hosts["c"].browser() as browser:
            self.assertEqual((await browser.get("/manage/compute/jobs/"+uid+"/download")).status_code, 404)
            self.assertEqual((await browser.get("/manage/studio/inputs/"+uid+"/0")).status_code, 404)
        return row

    async def test_train_from_another_member_and_never_activate_on_receipt(self):
        a, b, c = await self.prepare(bed_model.Trainer.id)
        a.config["devices"][0].update(bed_photo_policy=bed_check.POLICY, bed_photo_opt_in="now")
        photos = a.reprints.photos
        for n in range(12):
            for label in bed_model.LABELS:
                photo = bed_check.Check(0, image=image(n, label), captured=2000+n)
                photos.add("test", photo, label, "web", "history", 1, "textured", dict(record=n+1))
        await a.catalog.tick()
        await b.content.tick()
        await c.content.tick()
        uid = "1"*32
        async with self.hosts["c"].browser() as browser:
            listing = (await browser.get(bed_ai.API)).json()
            cam, = listing["cameras"]
            self.assertIsNone(cam.get("device"))
            self.assertTrue(cam["studio"])
            self.assertEqual([cam["clear"], cam["occupied"]], [12, 12])
            response = await browser.post(bed_ai.API, json=dict(action="queue-train",
                                                camera=self.key, target=None, id=uid))
            self.assertEqual(response.status_code, 200, response.text)
        row = await self.finish_without_source(uid, a, b, c)
        version = row["result"]["sha"]
        async with self.hosts["c"].browser() as browser:
            # An internal hash must never turn a private-format training packet
            # into an independent, downloadable slicing draft.
            for digest in (row["input"]["sha"], version, next(iter(row["samples"]))):
                response = await browser.post("/manage/studio/drafts", json=dict(
                    id="2"*32, sha256=digest, attachments=[], parameters=dict(provider="bambu-studio",
                    model="A1", format="stl", diameter="0.4", color="0078FF", bed="textured", plate="1")))
                self.assertEqual(response.status_code, 409)
                self.assertIsNone(c.work.get("2"*32))
        service = c.reprints.photos.ai
        status = await service.status()
        self.assertEqual([job["id"] for job in status["jobs"]], [uid])
        self.assertEqual(status["jobs"][0]["phase"], "ready")
        self.assertEqual(status["cameras"][0]["versions"][0]["version"], version)
        self.assertNotIn(self.key, service.store.catalog())
        self.assertNotIn(bed_model.Inspector.id, c.room.plugins.drivers)
        self.assertNotIn(self.key, b.reprints.photos.ai.store.catalog())
        await b.revoke(a.me)
        for member in (b, c):
            self.assertEqual(member.work.get(uid)["status"], "done")
            self.assertIn(version, member.catalog.models())
            self.assertTrue(await member.content.read(row["input"]["sha"]))
            self.assertTrue(await member.content.read(version))

    async def test_analysis_repairs_the_report_without_the_origin_or_duplicate_debit(self):
        a, b, c = await self.prepare(filament_analysis.Analyzer.id)
        now = int(time.time())
        record(a.history, now-800, now-610, device="test", task="Example")
        await a.catalog.tick()
        service = a.room.plugins.analysis
        service.plugins.limits["offload"] = True
        plate = service.ledger.next()[-1]
        self.assertTrue(plate)
        uid = studio_workloads.analysis_id(a.log.group, plate.options())
        self.assertIn(plate.sha, a.catalog.files())
        service.plugins.limits["offload"] = False
        self.assertFalse(await studio_workloads.analyze(a, service, plate))
        self.assertIsNone(a.work.get(uid))
        service.plugins.limits["offload"] = True
        await service.tick()
        self.assertIsNotNone(a.work.get(uid))
        await service.tick()
        self.assertEqual(list(a.state.compute), [uid])
        row = await self.finish_without_source(uid, a, b, c)
        self.assertEqual(row["kind"], "analysis")
        async with self.hosts["c"].browser() as browser:
            api = "/manage/studio/tasks?window=40&background="
            ordinary = (await browser.get(api+"0")).json()
            self.assertFalse(ordinary["compute"])
            self.assertEqual(ordinary["backgroundCount"], 1)
            self.assertEqual((await browser.get(api+"1")).json()["compute"][0]["id"], uid)
        self.assertIn("detail", row["details"])
        current, = [r for r in c.catalog.reports().rows if r.state == "FINISH"]
        self.assertFalse(current.pending)
        self.assertTrue(current.detail and current.detail.materials)
        for k in "abc":
            self.wire(k, "abc")
        await self.poll("abc")
        await self.converge("abc", 2)
        await a.content.tick()
        await service.tick()
        self.assertEqual(service.ledger.next()[0], 0,
                         (a.work.get(uid)["status"], a.state.slot, b.state.slot, service.ledger.next(),
                          service.reused, service.message, service.local_retry))
        self.assertEqual(service.reused, 1)
        self.assertEqual(len(a.state.compute), 1)
        digest = row["result"]["sha"]
        async def change(action):
            return await b.catalog.organize(dict(action=action, files=[plate.sha], folders=[],
                                                  revision=b.state.directory.revision))
        await change("trash")
        self.assertIsNone(c.work.get(uid))
        self.assertTrue(c.vault.has(digest))
        await change("restore")
        self.assertEqual(c.work.get(uid)["result"]["sha"], digest)
        await change("trash")
        result = await change("purge")
        self.assertEqual(result["cleanup"]["deleted"], 1, result["cleanup"])
        self.assertIsNone(c.work.get(uid))
        self.assertFalse(c.vault.has(digest))
        self.assertFalse(c.vault.has(plate.sha))
