"""Two real ASGI applications, fake links/devices and isolated temporary storage."""
import asyncio
import io
import json
import time
import unittest
import zipfile
from unittest.mock import patch

from fastapi import HTTPException

import bed_check
import file_folders
import mesh
import replica_data
import replication
import storage_info
import studio_dataset
from replica_recover import restore
from replica_store import Store, stored_spec
from test_bed_check import picture
import test_mesh as fixtures
import test_replication as pair


class Studio(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = pair.Replicas.asyncSetUp
    rescan = pair.Replicas.rescan

    async def seed(self, count=1, shared=True):
        self.photos = self.b.admin.state.photos
        self.config = self.photos.config
        self.config.update(devices=[dict(id="test", serial="dummy", name="A1", bed_photo_opt_in="epoch",
                                         bed_photo_policy=bed_check.POLICY if shared else None)])
        self.img = bed_check.jpeg(picture())
        check = bed_check.Check(0, image=self.img, captured=time.time())
        for _ in range(count):
            self.photos.add("test", check, "pending", "web", "history", 1, "textured",
                            dict(record=1, sha256=self.payload.info["sha256"], entry=None))
        return self.photos.list("test")

    async def view(self, client):
        res = await client.post("/manage/dataset/list", json={})
        self.assertEqual(res.status_code, 200, res.text[:128])
        return res.json()["sources"][1]

    async def edit(self, client, value, *items, code=200):
        changes = [dict(id=item["id"], revision=item["revision"]) for item in items]
        res = await client.post("/manage/dataset/edit", json=dict(node=self.node, value=value, changes=changes))
        self.assertEqual(res.status_code, code, res.text[:140])

    async def test_legacy_rows_are_private_even_after_reenable_and_other_members_cannot_reach_them(self):
        legacy, = await self.seed(shared=False)
        self.assertFalse(bed_check.epoch(self.config["devices"][0]))
        self.assertFalse(legacy["shared"])
        self.config["devices"][0]["bed_photo_policy"] = bed_check.POLICY
        await self.rescan()
        self.assertNotIn("dataset", self.sender.snapshot.spec["documents"])
        async with self.a.browser() as c:
            self.assertEqual((await self.view(c))["items"], [])
            self.assertEqual((await c.post("/manage/dataset/image", json={
                "node": self.node, "id": legacy["id"]})).status_code, 404)
            await self.edit(c, "trash", legacy, code=404)
            for path in (mesh.DATASET, self.b.base + mesh.DATASET):
                self.assertIn((await c.post(path, json={"action": "list"})).status_code, (403,404))
            self.assertEqual((await c.post("/manage/dataset/list", json={}, headers={
                "origin": "https://outside.test"})).status_code, 403)
        self.assertEqual(len(self.photos.list("test")), 1)
        with self.photos.database() as db:
            db.execute("DELETE FROM sample_info")
        self.photos.edit_many([{"id":legacy["id"], "revision":0}], "clear", "本机")
        self.assertEqual(self.photos.list("test")[0]["label"], "clear")
        self.assertEqual(self.photos.catalog(shared=True)["items"], [])

    async def test_offline_sample_is_read_only_and_becomes_private_after_peer_unpairs(self):
        await self.seed()
        await self.rescan()
        key = replication.identity(self.left.links[self.pk])
        self.left.update(fixtures.A, {})
        async with self.a.browser() as c:
            source = await self.view(c)
            item, = source["items"]
            selection = dict(node=self.node, id=item["id"])
            self.assertFalse(source["writable"])
            self.assertEqual((await c.post("/manage/dataset/image", json=selection)).status_code, 200)
            await self.edit(c, "occupied", item, code=409)

            self.right.change(fixtures.choice(self.right.status()["peers"][0], "remove"))
            self.left.update(fixtures.A, {self.pk: fixtures.B})
            self.assertFalse(await self.left.pull(self.pk))
            self.assertFalse(self.left.can_snapshot(self.pk))
            for headers in ({}, {"X-Lab-View": "first"}):
                result = (await c.post("/manage/dataset/list", json={}, headers=headers)).json()
                self.assertFalse(any(r["items"] for r in result["sources"] if r["node"] == self.node))
                self.assertNotIn(self.node, [r["node"] for r in result["sources"]])
                self.assertNotIn(self.node, [r["node"] for r in result["sources"][0]["copies"]])
            for action in ("image", "thumb"):
                response = await c.post("/manage/dataset/" + action, json=selection)
                self.assertEqual(response.status_code, 404)
            one = await c.post("/manage/dataset/list", json=dict(node=self.node),
                               headers={"X-Lab-View": "progress"})
            self.assertEqual(one.status_code, 404)
            batch = [selection | dict(revision=item["revision"])]
            export = await c.post("/manage/dataset/export", json=dict(selection=batch, files=True))
            self.assertEqual(export.status_code, 409)
        self.assertIn(key, self.store.datasets)
        self.assertIsNone(self.store.offline(key))

    async def test_revocation_during_thumbnail_does_not_return_private_bytes(self):
        item, = await self.seed()
        await self.rescan()
        self.left.update(fixtures.A, {})
        original = asyncio.to_thread

        async def after_decode(fn, *args, **kw):
            result = await original(fn, *args, **kw)
            if fn is studio_dataset.thumbnail:
                self.left.studio.revoked.add(self.node)
            return result

        async with self.a.browser() as c:
            with patch("studio_dataset.asyncio.to_thread", side_effect=after_decode):
                res = await c.post("/manage/dataset/thumb", json=dict(node=self.node, id=item["id"]))
        self.assertIn(self.node, self.left.studio.revoked)
        self.assertEqual(res.status_code, 404)

    async def test_first_read_can_render_existing_replica_before_peer_list(self):
        await self.seed(2)
        await self.rescan()
        async with self.a.browser() as c:
            with patch.object(self.left, "file_request", side_effect=AssertionError("unexpected network")):
                first = await c.post("/manage/dataset/list", json={}, headers={"X-Lab-View":"first"})
            data = first.json()
            self.assertTrue(data["refreshing"])
            early = data["sources"][1]
            self.assertEqual(len(early["items"]), 2)
            self.assertFalse(early["writable"])
            self.assertTrue(early["replica"])
            self.assertEqual(data["pending"], [self.node])
            headers = {"X-Lab-View": "progress"}
            with patch.object(self.left, "file_request", side_effect=AssertionError("unexpected network")):
                own = await c.post("/manage/dataset/list", json={"node": self.left.identity["nodeId"]},
                                   headers=headers)
            self.assertTrue(own.json()["source"]["local"])
            updated = await c.post("/manage/dataset/list", json={"node": self.node}, headers=headers)
            self.assertEqual(updated.json()["source"]["node"], self.node)
            self.assertTrue(updated.json()["source"]["writable"])
            self.assertEqual((await c.post("/manage/dataset/list", json={"node": self.node})).status_code, 400)
            self.assertEqual((await c.post("/manage/dataset/list", json={"node": "f"*32},
                                           headers=headers)).status_code, 404)
            self.assertTrue((await self.view(c))["writable"])

    async def test_collaborative_labels_dedupe_offline_and_recovery(self):
        one, two = await self.seed(2)
        self.config["devices"][0].pop("bed_photo_opt_in")
        before = self.b.db.print_queues(["test"])
        await self.rescan()
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
        self.assertEqual(self.sender.snapshot.spec["images"], [replica_data.sha(self.img)])
        self.assertNotIn("dataset", json.loads(self.sender.snapshot.legacy)["documents"])
        async with self.a.browser() as c:
            src = await self.view(c)
            self.assertTrue(src["writable"])
            self.assertEqual(src["backup"], "verified")
            self.assertEqual(len(src["items"]), 2)
            await self.edit(c, "clear", one)
            await self.edit(c, "uncertain", two, one, code=409)
            self.assertEqual(self.photos.list("test")[1]["label"], "pending")
            first = (await self.view(c))["items"][0]
            self.assertEqual(first["revision"], 1)
            self.assertEqual((await self.view(c))["backup"], "pending")
            await self.edit(c, "occupied", first)
            first = (await self.view(c))["items"][0]
            self.assertEqual([e["label"] for e in first["history"]], ["clear", "occupied"])
            await self.edit(c, "exclude", first)
            self.assertEqual(len(self.photos.list("test")), 1)
            first = (await self.view(c))["items"][0]
            self.assertTrue(first["excluded"])
            await self.edit(c, "clear", first, code=409)
            selection = [{"id":first["id"], "node":self.node, "revision":first["revision"]}]
            self.assertEqual((await c.post("/manage/dataset/export", json={
                "selection": selection, "files":False})).status_code, 409)
            await self.edit(c, "include", first)
            first = (await self.view(c))["items"][0]
            await self.edit(c, "trash", first)
            self.assertEqual(len(self.photos.list("test")), 1)
            self.assertTrue((await self.view(c))["items"][0]["trashed"])
            await self.edit(c, "restore", (await self.view(c))["items"][0])
            current = (await self.view(c))["items"][0]
            self.assertEqual(current["history"], first["history"])
            self.assertEqual(current["task"], one["task"])
            self.assertEqual(self.b.db.print_queues(["test"]), before)
            await self.rescan()
            points = self.store.manifest_paths(self.node)
            self.assertEqual(len(points), 2)
            self.assertEqual([p.name for p in self.store.objects.iterdir() if p.read_bytes() == self.img],
                             [one["sha256"]])
            self.left.update(fixtures.A, {})
            self.receiver.store = Store(self.store.root)
            self.receiver.store.refresh()
            offline = await self.view(c)
            self.assertFalse(offline["writable"])
            self.assertTrue(offline["replica"])
            self.assertEqual(len(offline["items"]), 2)
            await self.edit(c, "clear", current, code=409)
            self.assertEqual((await c.post("/manage/dataset/image", json={
                "node":self.node, "id":current["id"]})).content, self.img)
            selection[0]["revision"] = current["revision"]
            export = await c.post("/manage/dataset/export", json={"selection":selection, "files":False})
            self.assertEqual(export.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(export.content)) as z:
                row, = json.loads(z.read("samples.json"))
                self.assertEqual(z.read(row["file"]), self.img)
                self.assertEqual(row["history"], current["history"])
        restored = self.temp / "restored"
        restore(self.store, points[0], restored)
        rebuilt = bed_check.Photos(restored, self.config)
        self.assertEqual(rebuilt.catalog(), self.photos.catalog())
        self.assertEqual(rebuilt.raw(one["id"]), self.img)
        self.assertEqual(self.receiver.capture().spec.get("images"), None)

    async def test_reconnect_expiry_and_purge_rewrite_old_points_without_undoing_other_tasks(self):
        a, b = await self.seed(2)
        await self.rescan()
        self.left.update(fixtures.A, {})
        self.photos.edit_many([dict(id=a["id"], revision=0)], "trash", "studio")
        with self.photos.database() as db:
            db.execute("UPDATE sample_info SET trashed=? WHERE id=?",
                       (int(time.time()) - 31 * 86400, a["id"]))
        await self.sender.scan()
        self.assertIn(a["id"], self.photos.tombstones())
        self.a.connect(self.b)
        await self.rescan()
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
        self.assertTrue(self.store.blob(a["sha256"]).exists())  # second copy uses the same pixels
        async with self.a.browser() as client:
            self.assertEqual([row["id"] for row in (await self.view(client))["items"]], [b["id"]])
            await self.edit(client, "purge", b, code=409)
            await self.edit(client, "trash", b)
            await self.edit(client, "purge", (await self.view(client))["items"][0])
        await self.rescan()
        self.assertFalse(self.store.blob(a["sha256"]).exists())
        self.assertEqual(len(self.store.deleted(self.node)), 2)
        self.assertTrue(self.store.manifest_paths(self.node))
        for i, path in enumerate(self.store.manifest_paths(self.node)):
            spec = stored_spec(path)
            self.assertEqual(self.store.dataset(spec)["items"], [])
            output = self.temp / f"restore-{i}"
            restore(self.store, path, output)
            self.assertFalse(bed_check.Photos(output, self.config).list("test"))
            self.assertTrue(json.loads((output / "queue-review/records.json").read_text())["pending"]["print_queues"])
        self.assertFalse(any(p.read_bytes() == self.img for p in self.store.objects.iterdir()))

    async def test_legacy_peer_not_counted_as_media_backup_and_invalid_media_not_promoted(self):
        await self.seed()
        await self.rescan()
        self.left.details[self.pk]["sync"].pop("dataset", None)
        async with self.a.browser() as c:
            result = await self.view(c)
            self.assertEqual(result["status"], "unsupported")
            self.assertFalse(result["writable"])
        with self.photos.database() as db:
            db.execute("UPDATE samples SET image=?", (b"invalid",))
            db.execute("UPDATE sample_info SET digest=?", (replica_data.sha(b"invalid"),))
        await self.rescan()
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "error")
        self.assertEqual(len(self.store.manifest_paths(self.node)), 1)

    async def test_file_organization_storage_dedupe_persistence_and_recovery(self):
        await self.seed(2)
        sha = self.payload.info["sha256"]
        history = self.b.db
        before = history.print_queues(["test"])
        def edit(action, **data):
            return file_folders.change(history, dict(action=action, revision=file_folders.read(history)["revision"], **data))
        edit("rename", sha=sha, name="模型.3mf")
        edit("create", name="打印", parent=2)
        edit("relocate", files=[sha], folders=[], parent=3)
        with self.assertRaises(HTTPException):
            edit("relocate", files=[sha], folders=[2], parent=3)
        edit("trash", files=[sha], folders=[2])
        self.assertEqual(edit("purge", files=[], folders=[2])["cleanup"]["skipped"], 1)
        self.assertIsNotNone(history.original(sha))
        hidden = file_folders.read(history)
        self.assertIn(2, hidden["hidden"])
        self.assertNotIn("trash", hidden)
        edit("restore", files=[], folders=[2])
        edit("trash", files=[sha], folders=[])
        await self.rescan()
        output = self.temp / "reload"
        restore(self.store, self.store.manifest_paths(self.node)[0], output)
        from print_history import History
        restored = History(output / replica_data.HISTORY)
        self.addCleanup(lambda: restored.db.close())
        self.assertEqual(file_folders.read(restored), file_folders.read(history))
        self.assertEqual(history.print_queues(["test"]), before)
        async with self.b.browser() as c:
            storage = (await c.get("/manage/files/storage")).json()
            self.assertEqual(storage["photos"], {"count":2, "used":len(self.img)*2})
            self.assertGreater(storage["disk"]["free"], 0)
            self.assertEqual(storage["cache"]["used"], 0)
        parts = storage_info.local(history, [{"sha256":sha,"size":1},{"sha256":"c"*64,"size":8}])
        self.assertEqual(parts["temporary"], {"count":1, "used":8})
        self.assertEqual(len(history.files({})), parts["archive"]["count"]+parts["queue"]["count"])
        with patch("storage_info.shutil.disk_usage", side_effect=OSError()):
            info = storage_info.report(self.two, history, [], self.right, self.photos)
        self.assertIsNone(info["disk"])
        self.assertEqual(info["photos"]["count"], 2)

    async def test_stale_source_cannot_republish_after_offline_restore_or_quota_failure(self):
        row, = await self.seed()
        await self.rescan()
        earlier = self.photos.catalog(shared=True)
        ident = dict(id=row["id"], revision=0)
        self.photos.edit_many([ident], "trash", "tester")
        self.photos.edit_many([dict(ident, revision=1)], "purge", "tester")
        # Even a recipient which cannot fit a new full copy must learn about the deletion.
        with patch.object(self.store, "limit", 1):
            await self.rescan()
            self.assertIn(row["id"], self.store.deleted(self.node))
            self.assertFalse(self.store.blob(row["sha256"]).exists())
        self.receiver.store = self.store = Store(self.store.root)
        self.store.refresh()
        # Simulate a source rolling back to an old SD card image without its journal.
        with self.photos.database() as db:
            db.execute("DELETE FROM sample_tombstones")
            bed_check.restore_samples(db, earlier, lambda digest: self.img)
        self.assertTrue(self.photos.list("test"))
        async with self.a.browser() as client:
            self.assertFalse((await self.view(client))["items"])
            self.assertEqual((await client.post("/manage/dataset/image", json=dict(
                node=self.node, id=row["id"]))).status_code, 404)
            await self.edit(client, "clear", row, code=404)
        with patch.object(self.left, "file_request", wraps=self.left.file_request) as transport:
            await self.rescan()
            self.assertFalse(any(row["sha256"] in call.args[1] for call in transport.await_args_list))
            self.assertFalse(self.store.blob(row["sha256"]).exists())
        self.assertTrue(await self.right.pull(fixtures.A.id))
        await self.sender.sync(fixtures.A.id)
        self.assertFalse(self.photos.list("test"))
        self.assertIn(row["id"], self.photos.tombstones())
        await self.rescan()
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
        self.assertFalse(self.store.blob(row["sha256"]).exists())

    async def test_retention_and_interrupted_replication_do_not_undo_each_other(self):
        row, = await self.seed()
        await self.rescan()
        owner = replication.identity(self.left.links[self.pk])[1]
        before = self.sender.snapshot.spec
        hold = self.store.manifest_paths(self.node)[0].with_suffix(".hold")
        hold.touch()
        self.store.prepare(before, owner)
        old = self.store.pending(before, owner)
        self.assertTrue(old.exists())
        self.photos.edit_many([dict(id=row["id"], revision=0)], "trash", "tester")
        with self.photos.database() as db:
            db.execute("UPDATE sample_info SET trashed=? WHERE id=?", (int(time.time())-bed_check.RETENTION,
                                                                       row["id"]))
        with self.assertRaises(HTTPException):
            self.photos.edit_many([dict(id=row["id"], revision=1)], "restore", "tester")
        self.assertEqual(self.photos.catalog()["items"], [])
        self.store.scrub(self.node, self.photos.tombstones())
        self.assertFalse(old.exists())
        self.assertFalse(hold.exists())
        self.assertTrue(self.store.manifest_paths(self.node)[0].with_suffix(".hold").exists())
        await self.seed()
        await self.sender.scan()
        new = self.sender.snapshot
        digest = new.spec["documents"]["dataset"]
        self.store.prepare(new.spec, owner)
        self.store.append(digest, new.spec["sizes"][digest], 0, new.block(digest, 0))
        self.store.refresh()
        self.assertTrue(self.store.pending(new.spec, owner).exists())
        await self.rescan()
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
        self.assertFalse(self.store.pending(new.spec, owner).exists())
