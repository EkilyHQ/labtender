"""The studio retains shared media and labels, never private or purged media."""
import asyncio
import io
import time
import zipfile

from fastapi import HTTPException

import bed_check
import test_membership as membership
from test_bed_check import picture
from test_studio_devices import StudioLab


class TestSamples(StudioLab):
    async def test_legacy_member_during_rollout_can_replay_the_shared_sample(self):
        a, b, _ = await self.prepare()
        proposal = dict(type="sample", scope="studio", id="e"*64)
        a.catalog_formats[b.me] = 1
        legacy = a.catalog.for_wire(proposal)
        self.assertEqual(legacy["scope"], "borrowed")
        self.assertEqual(legacy["ownership"], "studio")
        self.assertEqual(proposal["scope"], "studio")
        a.catalog_formats[b.me] = 2
        self.assertEqual(a.catalog.for_wire(proposal), proposal)
        self.assertEqual(b.catalog.records("sample")[0]["scope"], "studio")

    async def prepare(self, *, legacy=False):
        a, b, c = await self.devices()
        self.photos = a.reprints.photos
        self.node = self.photos.dataset.node
        self.raw = bed_check.jpeg(picture())
        frame = bed_check.Check(0, image=self.raw, captured=time.time())
        self.photos.add("test", frame, "pending", "web", "manual", None, None)
        a.config["devices"][0].update(bed_photo_policy=bed_check.POLICY, bed_photo_opt_in="now")
        self.photos.add("test", frame, "pending", "web", "manual", None, None)
        private, = (v for v in self.photos.list("test") if not v["shared"])
        sample, = self.photos.catalog(shared=True)["items"]
        self.id, self.private = sample["id"], private["id"]
        self.sha = sample["sha256"]
        if legacy:
            from unittest.mock import patch
            source = a.catalog.changes
            def old_wire(*args):
                return [dict(row, scope="borrowed") if row["type"] == "sample" else row
                        for row in source(*args)]
            with patch.object(a.catalog, "changes", old_wire):
                await a.catalog.tick()
        else:
            await a.catalog.tick()
        for member in (b, c):
            await member.content.tick()
            self.assertEqual(len(member.catalog.records("sample")), 1)
            self.assertTrue(member.vault.has(self.sha))
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        return a, b, c

    async def test_offline_edits_conflict_and_returning_disk(self):
        a, b, c = await self.prepare()
        left = b.reprints.photos.dataset
        right = c.reprints.photos.dataset
        listing = await left.index(first=True)
        owner, = (r for r in listing["sources"] if r["node"] == self.node)
        self.assertEqual([r["id"] for r in owner["items"]], [self.id])
        self.assertTrue(owner["studio"] and owner["writable"])
        self.assertEqual(await left.image(self.node, self.id), self.raw)
        with self.assertRaises(HTTPException):
            await left.image(self.node, self.private)
        change = [dict(id=self.id, revision=0)]
        results = await asyncio.gather(left.edit(self.node, change, "occupied"),
                                       right.edit(self.node, change, "clear"), return_exceptions=True)
        self.assertEqual(results.count({"ok": True}), 1)
        self.assertIsInstance(next(r for r in results if r != {"ok": True}), HTTPException)
        await self.converge("bc", 2)
        selection = [dict(id=self.id, revision=1, node=self.node)]
        async with self.hosts["b"].browser() as client:
            res = await client.post("/manage/dataset/export", json=dict(selection=selection, files=False))
            self.assertEqual(res.status_code, 200, res.content[:128])
            with zipfile.ZipFile(io.BytesIO(res.content)) as files:
                self.assertEqual(files.read(self.node + "/" + self.id + ".jpg"), self.raw)
        for step, action in enumerate(("trash", "restore", "trash", "purge"), 1):
            await left.edit(self.node, [dict(id=self.id, revision=step)], action)
        self.assertFalse(c.vault.has(self.sha))
        with self.assertRaises(HTTPException):
            await right.image(self.node, self.id, True)
        with self.assertRaises(HTTPException):
            await right.export(selection, True)
        for k in "abc":
            self.wire(k, "abc")
        await self.poll("abc")
        await self.converge("abc", 2)
        await a.catalog.tick()
        self.assertEqual([v["id"] for v in self.photos.list("test")], [self.private])
        self.assertIn(self.id, self.photos.tombstones())
        self.assertFalse(a.catalog.records("sample"))

    async def test_legacy_revocation_removes_transport_not_signed_samples_or_history(self):
        a, b, c = await self.prepare(legacy=True)
        source = a.me
        sample, = b.catalog.records("sample")
        self.assertEqual(sample["scope"], "studio")
        self.assertEqual(b.state.imported[sample["id"]]["source"], source)
        await c.revoke(a.me)
        position = b.journal.position()
        b.disconnect()
        b = membership.reboot(self, "b").center
        self.wire("b", "b")
        self.assertEqual(b.journal.position(), position)
        self.assertEqual(b.catalog.records("sample"), [sample])
        self.assertTrue(b.vault.has(self.sha))
        self.assertIsNone(b.peer(source))
        dataset = b.reprints.photos.dataset
        self.assertEqual(dataset.scope(self.node), (None, None))
        self.assertEqual(dataset.archive(self.node), (b, source))
        with self.assertRaises(HTTPException):
            dataset.peer(self.node)
        listing = await dataset.index()
        archive, = [r for r in listing["sources"] if r["node"] == self.node]
        self.assertEqual([v["id"] for v in archive["items"]], [self.id])
        self.assertFalse(archive["online"])
        self.assertFalse(archive["writable"])
        for small in (True, False):
            self.assertTrue(await dataset.image(self.node, self.id, small))
        self.assertEqual(await dataset.image(self.node, self.id), self.raw)
        export = await dataset.export([dict(id=self.id, revision=0, node=self.node)], True)
        self.assertEqual(export.status_code, 200)
        await export.background()
        with self.assertRaises(HTTPException):
            await dataset.image(self.node, self.private)
        self.wire("b", "bc")
        await self.poll("bc")
        await dataset.edit(self.node, [dict(id=self.id, revision=0)], "clear")
        self.assertEqual(c.catalog.samples(source)[self.id]["value"]["label"], "clear")
        self.assertEqual(c.catalog.samples(source)[self.id]["source"], source)


    async def test_version_does_not_install_driver_or_activate(self):
        from device_templates import catalog
        from test_bed_ai import generate
        import bed_model
        a, b, c = await self.devices()
        custom = dict(catalog(a.config)["bambu-a1"], name="Fixture")
        a.config["templates"] = {"custom-" + "f"*32: custom}
        payload = generate(self.key)
        v = a.reprints.photos.ai.store.put(payload, self.key)
        a.reprints.photos.ai.store.select(self.key, v, None, False)
        await a.catalog.tick()
        await b.content.tick()
        self.wire("b", "b")
        async with self.hosts["b"].browser() as client:
            info = (await client.get("/manage/devices")).json()
            shared, = info["studioTemplates"]
            self.assertEqual(shared["definition"]["name"], "Fixture")
            self.assertTrue(shared["builtin"])
            self.assertNotIn(shared["id"], {t["id"] for t in info["templates"]})
        ai = b.reprints.photos.ai
        cam, = [row for row in (await ai.status())["cameras"] if row["camera"] == self.key]
        self.assertEqual(cam["versions"][0]["version"], v)
        self.assertIsNone(cam["active"])
        with self.assertRaises(bed_model.Invalid):
            await ai.change(dict(action="activate", camera=self.key, version=v, expected=None))
        await ai.import_version(self.key, v)
        self.assertEqual(ai.store.raw(self.key, v), payload)
        self.assertIsNone(ai.store.catalog()[self.key]["active"])
        with self.assertRaises(bed_model.Invalid):
            ai.store.load(self.key)
