"""IPP traffic is fully mocked. Even a working read grant cannot submit photos."""
import asyncio
import time
from unittest.mock import Mock, patch

import photo_print
from photo import Photo
from shared_devices import fingerprint
from test_new_jobs import jpeg
from test_studio_center import Lab


class PhotoGate(Lab):
    async def setup_devices(self):
        self.media = "na_index-4x6_4x6in"
        self.calls = []
        self.answer = [{"job-id": 12}]
        self.data = jpeg()

        def request(host, paper, payload=None):
            if payload is not None:
                self.calls.append((host, paper))
            return self.answer
        self.enterContext(patch.object(photo_print, "ipp", side_effect=request))
        a, b, c = await self.start()
        self.nodes = dict(a=a, b=b, c=c)
        for name, center in self.nodes.items():
            row = dict(id="photo"+name, host="192.168.30.13", name="Photo", model="Smart 2 Pro",
                       templateId="princiao-smart-2-pro", enabled=True,
                       ipp_uuid="16d380bd-095d-48a0-bc13-60390d331974")
            self.key = fingerprint(row)
            center.config["devices"] = [row] if name != "c" else []
            p = Photo(row)
            status = dict(state="IDLE", accepting=True, ribbon=45, errors=[], media=self.media)
            p.latest = (time.time(), status)
            p.updated_tick = time.monotonic()
            p.read_status = Mock(return_value=(status, p.ipp_uuid, {"document-format-supported": "image/jpeg"}))
            p.stop = lambda: None
            center.printers[:] = [p]
        await a.devices.tick()
        c.devices.dynamic[self.key] = c.printers[0]
        for n in (b,c):
            await n.devices.fetch(self.key, n.state.devices[self.key])
        self.assertEqual((await self.send("a")).status_code,409)
        self.assertFalse(self.calls)
        preview = await a.tasks.preview(self.key)
        await a.tasks.migrate(self.key, preview["snapshot"], [], True)
        return a,b,c

    async def send(self, key, confirmed=True):
        c = self.nodes[key]
        p = c.printers[0]
        doc = photo_print.prepare(p, self.data, self.media)
        payload = dict(device=p.info["id"], upload=c.reprints.uploads.put(doc), confirmed=confirmed)
        async with self.hosts[key].browser() as browser:
            return await browser.post("/manage/jobs/photo/start", json=payload)

    async def test_no_borrowed_control_or_duplicate(self):
        a,b,c = await self.setup_devices()
        self.assertEqual((await self.send("c")).status_code,409)
        self.assertEqual((await self.send("b", False)).status_code,400)
        self.assertFalse(self.calls)
        res = await asyncio.gather(self.send("a"),self.send("b"))
        self.assertEqual(sorted(r.status_code for r in res), [202,409], [r.text for r in res])
        self.assertEqual(len(self.calls),1)
        await self.converge()
        for node in (a,b,c):
            item, = node.tasks.board()["jobs"]
            self.assertEqual((item["media"], item["status"], item["job"]), (self.media, "accepted", 12))
            self.assertIsNone(node.state.plans[self.key]["active"])
            self.assertFalse(node.state.tasks)

    async def test_verified_ipp_successor_can_edit_after_removing_the_initial_publisher(self):
        from device_templates import catalog
        a, b, c = await self.setup_devices()
        await b.revoke(a.me)
        self.assertFalse(b.state.devices[self.key]["rotate"])
        alt = dict(b.config["devices"][0], name="New name")
        p = next(p for p in b.printers if p.info["id"] == alt["id"])
        spec = catalog(b.config)[alt["templateId"]]
        await b.devices.publish(alt, p, spec, expected_revision=b.state.devices[self.key]["revision"])
        self.assertEqual(c.devices.profile(self.key)["row"]["name"], "New name")
        self.assertFalse(self.calls)

    async def test_unknown_never_retried(self):
        a,b,c = await self.setup_devices()
        self.answer = []
        reply = await self.send("b")
        self.assertEqual(reply.json(),dict(status="uncertain"))
        await self.converge()
        self.assertEqual((await self.send("a")).status_code,409)
        await a.tasks.reconcile()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(c.state.plans[self.key]["active"]["state"],"uncertain")
