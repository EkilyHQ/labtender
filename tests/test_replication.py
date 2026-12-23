"""Two in-process paired hosts. No printer, cloud, camera or real queue is used."""
import asyncio
import json
import os
from pathlib import Path
import io
import tempfile
import time
from types import SimpleNamespace
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from cryptography.exceptions import InvalidTag
from fastapi import FastAPI, Request

from admin import persist
from device_templates import BUILTINS, normalize
import jobs
import file_folders
import new_jobs
from test_new_jobs import sliced
from test_shared_files import PNG
from bed_check import Photos
import mesh
import nodes
import peer_details
from print_history import History
from replica_data import CHUNK, HISTORY, KEY_FILE, PHOTOS, Snapshot, sha, stats
from replica_recover import protect, restore
from replica_store import Store, stored_spec, retention, DAY
import replication
import test_mesh as fixtures
from test_reprint import archive


def project(host, request):
    sync = host.room.replication
    source = host.local | dict(locationId="1"*32, studioId="2"*32, name="Test host",
                               locationName="Test lab", revision="3"*32)
    system = {k: 17 for k in peer_details.METRICS}
    sample = dict(devices=[], system=system, timestamp=1770000000)
    row = nodes.describe(source, dict(devices=[]), sample, nodes.hardware(True), "0.23.0",
                         {}, "Running", demo=True, private=True, online=True)
    update = dict(checked=1700000000, latest=dict(version="0.24.1", notes="NOT SHARED"),
                  auto=False, supported=True, phase="available", failed=False, error="")
    return peer_details.profile(row, update, sync.own, sync.receipt(request.scope[mesh.CALLER]))


def mount(host, folder):
    host.dashboard = FastAPI()
    host.capable = True
    host.mode = "normal"
    @host.dashboard.get(mesh.OVERVIEW)
    async def overview(request: Request):
        result = {"devices": []}
        if host.capable:
            result["host"] = project(host, request)
            if host.mode == "bad":
                result["host"]["nodeId"] = "e"*32
        return result

    config = dict(devices=[dict(id="test", serial="not-a-real-serial", code="sensitive",
                                bed_photo_opt_in="epoch-1")], templates={},
                  templateSubscriptions={"studio-" + "e"*32: dict(url="https://example.com/private.json")})
    persist(folder / "config.json", config)
    persist(folder / "node.json", host.local)
    persist(folder / "materials.json", [{"id": "spool", "name": "PLA Basic", "remaining": 75}])
    flags = SimpleNamespace(switching=False, data={"scheduled": None}, lease=None, activity=lambda: "")
    sync = replication.Replication(host.room, folder, host.db, flags, config)
    sync.install(host.admin)
    return sync


class Hardware(unittest.TestCase):
    def test_windows_model_handles_family_or_product_without_serial(self):
        reg = MagicMock()
        fields = {"SystemProductName": "Model 02", "SystemFamily": "ThinkPad"}
        def lookup(key, field):
            if field not in fields:
                raise FileNotFoundError()
            return fields[field], 1
        reg.QueryValueEx.side_effect = lookup
        with (patch.dict("sys.modules", winreg=reg),
              patch.object(nodes, "os", SimpleNamespace(name="nt", cpu_count=lambda: 8)),
              patch("nodes.platform.win32_ver", return_value=("11", "10.0.22631", "", ""))):
            profile = nodes.hardware(False)
            self.assertEqual(profile["os"], "Windows 11 (10.0.22631)")
            self.assertEqual(profile["model"], "ThinkPad · Model 02")
            self.assertEqual({call.args[1] for call in reg.QueryValueEx.mock_calls}, set(fields))
            del fields["SystemFamily"]
            self.assertEqual(nodes.hardware(False)["model"], "Model 02")
            fields.clear()
            self.assertIsNone(nodes.hardware(False)["model"])


class Replicas(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.one, self.two = self.temp / "desk", self.temp / "pi"
        for path in [self.one, self.two]:
            path.mkdir()
        with patch.object(fixtures, "History", side_effect=lambda path: History(path.with_name(HISTORY))):
            self.a = fixtures.Host(self.one, fixtures.A, "a")
            self.b = fixtures.Host(self.two, fixtures.B, "b")
        for host in [self.a, self.b]:
            self.addCleanup(host.db.db.close)
        self.a.connect(self.b)
        self.b.connect(self.a)
        self.left, self.right = self.a.room, self.b.room
        self.receiver = mount(self.a, self.one)
        self.sender = mount(self.b, self.two)
        self.store = self.receiver.store
        self.node = self.b.local["nodeId"]
        self.pk = fixtures.B.id
        self.payload = archive()
        self.b.db.edit_queue("test", 0, add=dict(plate=self.payload.info["plate"],
                             record=None, task="new"), upload=self.payload)
        self.b.db.db.execute("INSERT INTO file_folders VALUES(2,0,'samples')")
        self.b.db.db.execute("INSERT INTO file_placements VALUES(?,2)", (self.payload.info["sha256"],))
        self.b.db.db.commit()
        await self.sender.scan()
        await self.receiver.scan()
        await fixtures.MeshTests.pair(self)

    async def rescan(self):
        await self.sender.scan()
        self.assertIsNotNone(self.sender.snapshot)
        self.assertTrue(await self.left.pull(self.pk))
        await self.receiver.sync(self.pk)

    async def test_sync_targets_follow_current_names_by_node(self):
        for key, name in (("one", "小娜"), ("two", "Mac")):
            self.left.links[key] = dict(name="节点 01", node=key)
            self.left.details[key] = dict(name=name, receipt={}, sync={})

        def names():
            return {c["node"]: c["name"] for c in self.receiver.local()["copies"]}

        self.assertEqual(names()["one"], "小娜")
        self.assertEqual(names()["two"], "Mac")
        self.left.details["two"]["name"] = "工作站"
        self.assertEqual(names()["two"], "工作站")
        self.left.details["two"] = None
        self.assertEqual(names()["two"], "节点 01")

    async def test_signed_isolated_metadata_and_on_disk_recovery_no_handoff(self):
        await self.receiver.tick()
        report = self.receiver.receipt(self.pk)
        self.assertEqual(report["phase"], "current")
        self.assertTrue(report["recoverable"])
        self.assertTrue(await self.right.pull(fixtures.A.id))
        self.assertTrue(self.sender.local()["copies"][0]["recoverable"])
        async with self.a.browser() as client:
            node = (await client.get("/manage/nodes")).json()[0]
            detail = node["sharing"]["peers"][0]["detail"]
            self.assertEqual(detail["system"]["cpu"], 17)
            self.assertEqual(detail["hardware"]["arch"], "aarch64")
            self.assertEqual(detail["software"]["latest"], "0.24.1")
            self.assertEqual(detail["devices"]["configured"], 0)
            self.assertNotIn("NOT SHARED", str(node))
            self.assertNotIn("network", detail)
            for url in (mesh.BACKUP, self.b.base + mesh.BACKUP):
                self.assertIn((await client.get(url)).status_code, [403, 404])
        async with self.b.raw() as client:
            self.assertEqual((await client.get(mesh.PREFIX + mesh.BACKUP)).status_code, 403)
        for file in self.store.objects.iterdir():
            data = file.read_bytes()
            for secret in (b"sensitive", b"not-a-real-serial", b"private.json"):
                self.assertNotIn(secret, data)
        self.left.update(fixtures.A, {})
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "offline")
        store = Store(self.store.root)
        store.refresh()
        self.assertTrue(store.copies[replication.identity(self.left.links[self.pk])]["recoverable"])
        restored = self.temp / "standalone"
        restore(store, store.manifest_paths()[0], restored)
        with self.assertRaises(ValueError):
            restore(store, store.manifest_paths()[0], restored)
        self.assertFalse((restored / "config.json").exists())
        self.assertFalse((restored / "mesh.json").exists())
        self.assertEqual(json.loads((restored / "materials.json").read_bytes())[0]["remaining"], 75)
        self.assertIn("official", json.loads((restored / "templates.json").read_bytes()))
        recovered = History(restored / HISTORY)
        self.addCleanup(recovered.connection().close)
        self.assertEqual(recovered.print_queues(["test"]), {})
        self.assertEqual(recovered.db.execute("SELECT count(*) FROM prints").fetchone()[0], 1)
        self.assertEqual(recovered.db.execute("SELECT folder FROM file_placements").fetchone()[0], 2)
        queue = json.loads((restored / "queue-review/records.json").read_bytes())
        self.assertEqual(len(queue["pending"]["print_queues"]), 1)
        file = next((restored / "queue-review").glob("*.3mf"))
        self.assertEqual(sha(file.read_bytes()), self.payload.info["sha256"])
        self.assertEqual(self.b.db.print_queues(["test"])["test"]["revision"], 1)
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    async def test_versions_survive_revocation_but_dashboard_access_ends(self):
        await self.receiver.tick()
        before = self.store.manifest_paths()[0]
        base = self.store.usage()
        with patch.object(self.left, "file_request", wraps=self.left.file_request) as transport:
            await self.receiver.sync(self.pk)
            self.assertEqual([call.args[1] for call in transport.await_args_list], [mesh.PURGED, mesh.BACKUP])
        self.assertEqual(self.store.usage(), base)
        self.assertEqual(self.store.manifest_paths(), [before])
        self.b.db.edit_queue("test", 1, entry=1)
        await self.rescan()
        self.assertEqual(len(self.store.manifest_paths()), 2)
        self.assertTrue(before.exists())
        restore(self.store, before, self.temp / "previous")
        self.assertTrue(list((self.temp / "previous/queue-review").glob("*.3mf")))
        self.left.change(fixtures.choice(self.left.status()["peers"][0], "remove"))
        self.receiver = replication.Replication(self.left, self.one, self.a.db, self.receiver.updates, {})
        self.assertFalse(list(self.receiver.store.pending_index()))
        self.receiver.store.refresh()
        self.assertTrue(self.receiver.store.manifest_paths())
        files, _, _ = await self.left.files.merged([], mode="first")
        self.assertFalse(files)
        key = self.payload.info["sha256"]
        url = f"/manage/files/library/{key}/1/download"
        async with self.a.browser() as client:
            self.assertNotEqual((await client.get(url)).status_code, 200)
        self.assertEqual(self.left.topology()["peers"], [])
        with patch.object(self.a.db, "original", return_value=None):
            self.assertIsNone(await self.left.files.local(key, owned=True))

    async def test_remote_unpair_blocks_borrowed_files_across_receiver_restarts(self):
        raw = sliced(extra={"Metadata/plate_2.png": PNG})
        key = sha(raw)
        with self.b.db.db as db:
            db.execute("INSERT INTO slice_files VALUES (?,?)", (key, raw))
        await self.rescan()
        self.assertEqual(self.store.original(key)[0], raw)
        self.right.change(fixtures.choice(self.right.status()["peers"][0], "remove"))
        self.assertFalse(await self.left.pull(self.pk))
        self.assertIsNone(self.store.original(key))

        cold = mesh.Mesh(self.left.path, self.a.local, persist, self.left.transport)
        store = replication.Replication(cold, self.one, self.a.db, self.receiver.updates, {}).store
        pending = list(store.pending_index())
        store.refresh()
        self.assertTrue(store.manifest_paths())  # Only private recovery remains.
        self.assertIsNone(store.original(key))
        self.assertFalse(pending or cold.snapshot_nodes() or cold.can_snapshot(self.pk))
        self.assertIn(self.node, cold.studio.blocked())
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    async def test_cold_catalog_is_display_only_until_verified(self):
        raw = sliced(extra={"Metadata/plate_2.png": PNG})
        key = sha(raw)
        with self.b.db.db as db:
            db.execute("INSERT INTO slice_files VALUES (?,?)", (key, raw))
        await self.rescan()
        keys = set(self.store.index())
        self.assertTrue(keys)
        self.left.update(fixtures.A, {})
        def cold():
            return replication.Replication(self.left, self.one, self.a.db, self.receiver.updates, {}).store
        with patch.object(Store, "read", side_effect=AssertionError("SQLite should suffice")):
            store = cold()
        self.assertEqual({i["sha256"] for i, _ in store.pending_index()}, keys)
        self.assertFalse(store.index() or store.copies or self.left.files.verified_copies())
        files, _, partial = await self.left.files.merged([], mode="first")
        self.assertTrue(partial)
        self.assertEqual({f["sha256"] for f in files}, keys)
        self.assertEqual(len(files), len(keys))
        self.assertTrue(all(f["snapshotOnly"] and not f.get("durable") and not f.get("cachedOriginal")
                            for f in files))
        self.assertFalse((await self.left.files.merged([]))[0])
        self.assertIn(key, keys)
        self.assertIsNone(store.original(key))
        self.assertIsNone(await self.left.files.local(key, owned=True))
        self.assertFalse(self.left.files.sources)
        async with self.a.browser() as client:
            url = f"/manage/files/library/{key}/1/download"
            self.assertNotEqual((await client.get(url)).status_code, 200)
        self.left.studio.revoked.add(self.node)
        self.assertFalse(list(store.pending_index()))
        self.left.studio.revoked.clear()
        store.refresh()
        self.assertFalse(list(store.pending_index()))
        self.assertEqual(set(store.index()), keys)
        self.assertTrue(store.original(key))
        self.assertEqual(set(self.left.files.verified_copies()), keys)

    async def test_catalog_migration_damage_and_interruption(self):
        await self.receiver.tick()
        keys = set(self.store.index())
        path = self.store.catalog_path
        path.unlink()
        def restore_index():
            store = Store(self.store.root)
            store.restore_catalog()
            self.assertEqual({i["sha256"] for i, _ in store.pending_index()}, keys)
            self.assertFalse(store.copies or store.library)
            return store
        store = restore_index()
        store.refresh()
        prior = path.read_bytes()
        with patch("replica_store.os.replace", side_effect=OSError("interrupted")):
            store._save_catalog()
        self.assertEqual(path.read_bytes(), prior)
        path.write_bytes(b"damaged")
        store = restore_index()
        store.refresh()
        self.assertEqual(set(store.index()), keys)
        store.blob(next(iter(keys))).write_bytes(b"bad")
        store = restore_index()
        store.refresh()
        self.assertFalse(store.index() or list(store.pending_index()))
        self.assertFalse(any(x["recoverable"] for x in store.copies.values()))

    async def test_catalog_tracks_changed_manifest_even_after_failed_checkpoint(self):
        extra = b"added"
        with self.b.db.db as db:
            db.execute("INSERT INTO slice_files VALUES (?,?)", (sha(extra), extra))
        await self.rescan()
        def pending():
            cold = Store(self.store.root)
            cold.restore_catalog()
            return {i["sha256"] for i, _ in cold.pending_index()}
        self.assertIn(sha(extra), pending())
        with self.b.db.db as db:
            db.execute("DELETE FROM slice_files WHERE sha=?", (sha(extra),))
        with patch.object(self.store, "_save_catalog"):
            await self.rescan()
        self.assertNotIn(sha(extra), pending())
        self.assertEqual(set(self.store.index()), pending())

    async def test_durable_offline_previews_reuse_cache_without_lending_another_host_our_copy(self):
        raw = sliced(extra={"Metadata/plate_2.png": PNG})
        content = jobs.Archive(io.BytesIO(raw), "copy.gcode.3mf", 2)
        self.b.db.edit_queue("test", 1, add=dict(plate=2, record=None, task="retained"), upload=content)
        await self.rescan()
        key = sha(raw)
        self.left.update(fixtures.A, {})
        files, _, _ = await self.left.files.merged([])
        item, = [f for f in files if f["sha256"] == key]
        self.assertTrue(item["uses"][0]["device"].startswith("@" + self.node + ":"))
        self.assertTrue(item["durable"])
        url = f"/manage/files/library/{key}/2"
        async with self.a.browser() as one:
            self.assertEqual((await one.get(url)).json()["sha256"], key)
            self.assertEqual((await one.get(url+"/cover")).content, PNG)
            self.assertIn(b"G1 X1", (await one.get(url+"/paths")).content)
        # A different browser can reuse the preview, even without rereading the durable object.
        with patch.object(self.store, "original", side_effect=AssertionError("unexpected disk parse")):
            async with self.a.browser() as two:
                self.assertEqual((await two.get(url+"/cover")).content, PNG)
                self.assertIn(b"G1 X1", (await two.get(url+"/paths")).content)
        self.assertIsNone(await self.left.files.local(key, owned=True))
        self.assertNotIn(key, self.receiver.capture().spec["slices"])
        # Rebuilt previews are borrowed too. They may not outlive the
        # pairing or reappear when the source moves this file to trash.
        self.assertTrue(self.left.files.cache.get(key, 2, "cover"))
        with patch.object(self.store, "authorized", return_value=False):
            self.assertIsNone(self.left.files.cache.get(key, 2, "cover"))
            self.assertEqual(self.left.files.cache.preview(key, 2), (None, set()))
            self.assertNotIn(key, {r[0] for r in self.left.files.cache.index()[1]})
            async with self.a.browser() as denied:
                for suffix in ("", "/cover", "/paths", "/download"):
                    self.assertEqual((await denied.get(url + suffix)).status_code, 404)
        self.assertTrue(self.left.files.cache.get(key, 2, "cover"))
        with self.left.files.cache.connection() as db:
            db.execute("DELETE FROM copies")
        self.assertEqual(self.store.original(key)[0], raw)
        async with self.a.browser() as third:
            self.assertEqual((await third.get(url+"/download")).content, raw)
        self.a.printer.client.publish.assert_not_called()

    async def test_late_folder_recovers_exact_previous_queue_content_only(self):
        # The original job was removed before its folder edit reached the source.
        raw = sliced(extra={"Metadata/plate_2.png": PNG})
        key = sha(raw)
        self.b.db.edit_queue("test", 1, add=dict(plate=2, record=None, task="temporary"),
                             upload=jobs.Archive(io.BytesIO(raw), "part.gcode.3mf", 2))
        await self.rescan()
        self.b.db.edit_queue("test", 2, entry=2)
        await self.rescan()
        self.assertNotIn(key, self.store.index())
        with self.b.db.db as db:
            db.execute("INSERT INTO file_placements VALUES (?,2)", (key,))
        await self.rescan()
        self.assertNotIn(key, self.sender.snapshot.spec["slices"])
        self.assertNotIn(key, self.left.files.verified_copies())
        self.assertEqual(self.store.original(key)[0], raw)
        self.assertEqual(len(self.b.db.queue_details("test")["items"]), 1)
        self.assertIsNone(self.a.db.original(key))
        self.store.refresh()
        self.assertEqual(self.store.index()[key]["uses"][0]["kind"], "cached")
        self.assertEqual(self.store.original(key)[0], raw)
        with patch.object(self.store, "authorized", return_value=False):
            self.assertIsNone(self.store.original(key))
        with self.b.db.db as db:
            db.execute("INSERT INTO hidden_folders VALUES(2,?)", (int(time.time()),))
        await self.rescan()
        self.assertIsNone(self.store.original(key))
        with self.b.db.db as db:
            db.execute("DELETE FROM hidden_folders")
        await self.rescan()
        self.assertIsNotNone(self.store.original(key))
        self.store.blob(key).write_bytes(b"corrupt")
        self.assertIsNone(self.store.original(key))
        self.store.refresh()
        self.assertNotIn(key, self.store.index())

    async def test_deleted_original_has_a_full_week_even_during_heavy_churn(self):
        with self.b.db.db as db:
            extra = b"prior-only"
            db.execute("INSERT INTO slice_files VALUES (?,?)", (sha(extra), extra))
        await self.rescan()
        before, = self.store.manifest_paths()
        os.utime(before, (time.time() - 30 * DAY,) * 2)
        with self.b.db.db as db:
            db.execute("DELETE FROM slice_files WHERE sha=?", (sha(extra),))
        await self.rescan()
        for i in range(4):
            persist(self.two / "materials.json", [{"id": str(i)}])
            await self.rescan()
        hold = before.with_suffix(".hold")
        self.assertTrue(hold.exists())
        restore(self.store, before, self.temp / "rollback")
        self.assertTrue(self.store.blob(sha(extra)).is_file())
        os.utime(hold, (time.time() - 8 * DAY,) * 2)
        persist(self.two / "materials.json", [])
        await self.rescan()
        self.assertFalse(before.exists())
        self.assertFalse(hold.exists())
        self.assertFalse(self.store.blob(sha(extra)).exists())

    async def test_unchanged_manifest_no_rewrite_and_version_retention(self):
        await self.receiver.tick()
        before = self.store.manifest_paths()[0]
        with patch.object(self.store, "prepare", side_effect=AssertionError("rewrote snapshot")):
            await self.receiver.sync(self.pk)
            self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
        self.assertEqual(self.store.manifest_paths(), [before])
        for i in range(5):
            persist(self.two / "materials.json", [{"id": str(i)}])
            await self.rescan()
        self.assertLessEqual(len(self.store.manifest_paths()), 4)
        self.assertGreaterEqual(len(self.store.manifest_paths()), 3)
        for path in self.store.manifest_paths():
            self.store.inspect(stored_spec(path), force=True)
        snapshots = []
        now = int(time.time()/DAY)*DAY + 60
        for minutes in (1, 2, 3, 4, DAY+5, DAY+6, 8*DAY+7):
            path = self.temp / str(minutes)
            path.touch()
            os.utime(path, (now-minutes, now-minutes))
            snapshots.append(path)
        with patch("replica_store.time.time", return_value=now):
            self.assertEqual(set(retention(snapshots)), {snapshots[i] for i in (3,5,6)})

    async def test_template_kit_can_be_imported_and_raw_credentials_are_not_mirrored(self):
        cfg = json.loads((self.two / "config.json").read_bytes())
        key = "custom-" + "d"*32
        template = BUILTINS["bambu-a1"] | dict(name="Studio model")
        cfg["templates"][key] = template
        cfg["publishedTemplates"] = dict(revision=3, templates={"item-one":template})
        persist(self.two / "config.json", cfg)
        await self.rescan()
        target = self.temp / "template-only"
        restore(self.store, self.store.manifest_paths()[0], target)
        portable = target / "templates" / (key+".json")
        self.assertEqual(normalize(json.loads(portable.read_bytes())), normalize(template))
        kit = json.loads((target / "templates.json").read_bytes())
        self.assertEqual(kit["published"]["revision"], 3)
        self.assertNotIn("private.json", str(kit))
        cfg["templates"][key]["code"] = "sensitive"
        persist(self.two / "config.json", cfg)
        with self.assertRaises(ValueError):
            self.sender.capture()

    async def test_pending_update_does_not_abort_an_active_copy(self):
        fetch = self.left.file_request
        async def schedule(pk, path, *args):
            self.assertTrue(self.receiver.transferring)
            self.receiver.updates.data["scheduled"] = "manual"
            return await fetch(pk, path, *args)
        with patch.object(self.left, "file_request", side_effect=schedule):
            await self.receiver.tick()
        self.assertTrue(self.receiver.receipt(self.pk)["recoverable"])
        self.assertFalse(self.receiver.transferring)
        self.receiver.next_pull.clear()
        with patch.object(self.receiver, "sync") as pull:
            await self.receiver.tick()
            pull.assert_not_awaited()

    async def test_scheduled_update_waiting_on_long_print_keeps_replication_active(self):
        self.receiver.updates.data["scheduled"] = "auto"
        self.receiver.updates.activity = lambda: "有正在打印的任务"
        await self.receiver.tick()
        self.assertTrue(self.receiver.receipt(self.pk)["recoverable"])
        self.receiver.updates.lease = "test"
        self.assertTrue(self.receiver.blocked())
        self.receiver.updates.lease = None
        self.receiver.updates.activity = lambda: ""
        self.assertTrue(self.receiver.blocked())
        self.a.printer.client.publish.assert_not_called()

    async def test_independent_library_recovery_preserves_roles_and_trash(self):
        db = self.b.db
        originals = {
            "part.stl": b"solid example\nendsolid example",
            "tool.step": b"ISO-10303-21;\nEND-ISO-10303-21;",
            "saved.3mf": sliced(header="; saved"),
            "notes.txt": b"old",
        }
        for name, data in originals.items():
            self.assertTrue(db.save_project(data, new_jobs.inspect_library(data, name), parent=2))
        # This upload has no project or historical print after it leaves the queue.
        raw = sliced(header="; held in trash")
        obj = jobs.Archive(io.BytesIO(raw), "released.3mf", 2)
        db.edit_queue("spare", 0, add=dict(record=None, plate=2, task="fixture"), upload=obj)
        originals["released.3mf"] = raw
        keys = {name: sha(data) for name, data in originals.items()}
        trashed = {keys["notes.txt"], keys["released.3mf"]}
        file_folders.change(db, dict(action="trash", files=sorted(trashed), folders=[],
                                     revision=file_folders.read(db)["revision"]))
        db.edit_queue("spare", 1, entry=1)
        file_folders.change(db, dict(action="pin", files=[keys["part.stl"]], folders=[2],
                                     revision=file_folders.read(db)["revision"]))
        self.assertTrue(set(keys.values()).isdisjoint(f["sha256"] for f in db.files({})))
        await self.rescan()
        self.assertEqual(self.sender.snapshot.spec["format"], 4)
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "current")
        self.left.update(fixtures.A, {})
        active = set(keys.values()) - trashed
        self.assertTrue(active <= self.store.index().keys())
        self.assertTrue(trashed.isdisjoint(self.store.index()))
        files, _, _ = await self.left.files.merged([], mode="first")
        replica = {f["sha256"]: f for f in files}
        self.assertTrue(replica[keys["part.stl"]]["project"])
        self.assertTrue(replica[keys["tool.step"]]["attachment"])
        self.assertFalse(replica[keys["saved.3mf"]].get("project"))
        self.assertFalse(trashed.intersection(replica))
        async with self.a.browser() as client:
            for name, digest in keys.items():
                if digest not in active:
                    self.assertIsNone(self.store.original(digest))
                    continue
                self.assertEqual(replica[digest]["uses"][0]["filename"], name)
                result = await client.get(f"/manage/files/library/{digest}/1/download")
                self.assertEqual(result.content, originals[name])
                self.assertIn(name, result.headers["content-disposition"])
                self.assertIsNone(await self.left.files.local(digest, owned=True))
            selected = ["part.stl", "saved.3mf", "tool.step"]
            bundle = await client.post("/manage/files/bundle", json={"files": [
                dict(sha256=keys[name], plate=1, name=name.split(".")[0]) for name in selected
            ]})
            self.assertEqual(bundle.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(bundle.content)) as z:
                self.assertCountEqual(z.namelist(), selected)
                for name in selected:
                    self.assertEqual(z.read(name), originals[name])

        # A cold, unverified checkpoint can describe the same files but cannot serve bytes.
        for rebuild in (False, True):
            if rebuild:
                self.store.catalog_path.unlink()
            cold = Store(self.store.root)
            cold.restore_catalog()
            seen = {row["sha256"]: row for row, _ in cold.pending_index()}
            self.assertEqual(seen, self.store.index())
            self.assertFalse(cold.index())
        out = self.temp / "restored"
        restore(self.store, self.store.manifest_paths()[0], out)
        history = History(out / HISTORY)
        self.addCleanup(history.connection().close)
        self.assertEqual(file_folders.read(history), file_folders.read(db))
        entries = {r["sha256"]: r for r in history.files({}, retained=True, describe=False)}
        for name, digest in keys.items():
            self.assertEqual(entries[digest]["uses"][0]["filename"], name)
            self.assertEqual(history.original(digest), originals[name])
        self.assertTrue(entries[keys["part.stl"]]["project"])
        self.assertTrue(entries[keys["tool.step"]]["attachment"])
        self.assertFalse(entries[keys["saved.3mf"]].get("project"))
        self.assertEqual(file_folders.trashed_files(history.connection()), trashed)
        self.assertEqual(history.connection().execute("SELECT count(*) FROM recycled_files").fetchone()[0], 2)
        self.assertEqual(history.connection().execute("SELECT count(*) FROM print_queues").fetchone()[0], 0)
        self.assertFalse((out / "originals-review").exists())

    async def test_library_negotiates_old_manifest_without_inventing_missing_identities(self):
        data = b"part attachment"
        key = sha(data)
        self.b.db.save_project(data, new_jobs.inspect_library(data, "part.step"), parent=2)
        await self.sender.scan()
        snap = self.sender.snapshot
        for field, path, doc in (("version", mesh.BACKUP, snap.legacy),
                                 ("studioVersion", mesh.STUDIO, snap.studio),
                                 ("supplyVersion", mesh.SUPPLY, snap.supply),
                                 ("libraryVersion", mesh.LIBRARY, snap.raw)):
            self.assertEqual(self.sender.own[field], sha(doc))
            self.assertEqual(await self.left.file_request(self.pk, path, 2**21), doc)
            self.assertEqual("library" in json.loads(doc)["documents"], path == mesh.LIBRARY)
        async with self.b.raw() as client:
            self.assertEqual((await client.get(mesh.PREFIX + mesh.LIBRARY)).status_code, 403)
        self.assertTrue(await self.left.pull(self.pk))
        del self.left.details[self.pk]["sync"]["libraryVersion"]
        await self.receiver.sync(self.pk)
        point, = self.store.manifest_paths()
        self.assertLess(stored_spec(point)["format"], 4)
        for export in (False, True):
            dest = self.temp / str(export)
            restore(self.store, point, dest, export_unlisted=export)
            review = dest / "originals-review"
            self.assertEqual(json.loads((review / "index.json").read_text()), {key: len(data)})
            raw = review / (key + ".bin")
            self.assertEqual(raw.exists(), export)
            if export:
                self.assertEqual(raw.read_bytes(), data)
            history = History(dest / HISTORY)
            self.addCleanup(history.connection().close)
            self.assertNotIn(key, [r["sha256"] for r in history.files({}, retained=True)])
        await self.rescan()
        self.assertEqual(self.store.index()[key]["uses"][0]["filename"], "part.step")

    async def test_invalid_library_cannot_replace_an_existing_point(self):
        data = b"part attachment"
        self.b.db.save_project(data, new_jobs.inspect_library(data, "part.step"))
        await self.rescan()
        prior, = self.store.manifest_paths()
        owner = replication.identity(self.left.links[self.pk])[1]
        for field, value in (("model_projects", ["a"*64, "other.stl", "", "[1]", 1]),
                             ("library_slices", [sha(data)]),
                             ("studio_pins", ["wrong", 1, 1]),
                             ("recycled_files", [sha(data), 0, "a1", "../unsafe.3mf", 2, 1])):
            spec = stored_spec(prior)
            old = spec["documents"]["library"]
            doc = json.loads(self.store.read(spec, old))
            doc[field].append(value)
            raw = json.dumps(doc).encode()
            key = sha(raw)
            spec["documents"]["library"] = key
            del spec["sizes"][old]
            spec["sizes"][key] = len(raw)
            self.store.prepare(spec, owner)
            self.store.append(key, len(raw), 0, raw)
            with self.assertRaises(ValueError):
                self.store.commit(spec, owner)
            self.assertEqual(self.store.manifest_paths(), [prior])
        restore(self.store, prior, self.temp / "restored")

    async def test_bad_logical_documents_are_not_promoted(self):
        await self.receiver.tick()
        prior, = self.store.manifest_paths()
        snapshot = self.sender.snapshot
        owner = replication.identity(self.left.links[self.pk])[1]
        for part in ("history", "materials"):
            spec = stored_spec(prior)
            key = spec["documents"][part]
            doc = json.loads(snapshot.payloads[key])
            if part == "history":
                doc["print_files"].append([999999, spec["slices"][0]])
            else:
                doc.append({"name": "missing ID"})
            data = json.dumps(doc).encode()
            digest = sha(data)
            spec["documents"][part] = digest
            del spec["sizes"][key]
            spec["sizes"][digest] = len(data)
            self.store.prepare(spec, owner)
            self.store.append(digest, len(data), 0, data)
            with self.assertRaises(ValueError):
                self.store.commit(spec, owner)
            self.assertEqual(self.store.manifest_paths(), [prior])
        restore(self.store, prior, self.temp / "undamaged")

    async def test_low_capacity_prevents_repair_but_never_gives_a_false_receipt(self):
        await self.receiver.tick()
        original = self.store.blob(self.sender.snapshot.spec["documents"]["materials"])
        original.write_bytes(b"!" * original.stat().st_size)
        with patch("replica_store.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            await self.receiver.sync(self.pk)
        item = self.receiver.receipt(self.pk)
        self.assertEqual(item["phase"], "space")
        self.assertTrue(item["damaged"])
        self.assertFalse(item["recoverable"])
        await self.receiver.sync(self.pk)
        self.assertTrue(self.receiver.receipt(self.pk)["recoverable"])
        self.left.reachable.clear()
        original.write_bytes(b"!" * original.stat().st_size)
        self.receiver.next_verify = 0
        await self.receiver.tick()
        report = self.receiver.receipt(self.pk)
        self.assertEqual(report["phase"], "offline")
        self.assertFalse(report["recoverable"])

    async def test_interrupted_resume_with_no_partial_recovery_point(self):
        data = os.urandom(CHUNK * 2 + 15)
        digest = sha(data)
        with self.b.db.db as db:
            db.execute("INSERT INTO slice_files VALUES(?,?)", (digest, data))
        original = self.left.file_request
        async def fail(pk, path, *args):
            if path.endswith(f"/{digest}/{CHUNK}"):
                self.left.reachable.clear()
                raise ConnectionError()
            return await original(pk, path, *args)
        with patch.object(self.left, "file_request", side_effect=fail):
            await self.rescan()
        self.assertFalse(self.store.manifest_paths())
        self.assertEqual(self.store.blob(digest).with_suffix(".part").stat().st_size, CHUNK)
        await self.receiver.tick()
        await self.left.pull(self.pk)
        with patch.object(self.left, "file_request", wraps=original) as tx:
            await self.receiver.tick()
            paths = [a.args[1] for a in tx.await_args_list]
            self.assertTrue(any(p.endswith(f"/{digest}/{CHUNK}") for p in paths))
            self.assertFalse(any(p.endswith(f"/{digest}/0") for p in paths))
        self.assertEqual(self.store.blob(digest).read_bytes(), data)
        self.assertTrue(self.receiver.receipt(self.pk)["recoverable"])

    async def test_corruption_capacity_and_failed_transfer_preserve_last_good(self):
        await self.receiver.tick()
        prior = self.store.manifest_paths()[0]
        persist(self.two / "materials.json", [{"id": "spool", "name": "new"}])
        await self.sender.scan()
        await self.left.pull(self.pk)
        with patch("replica_store.shutil.disk_usage", return_value=SimpleNamespace(free=1)):
            await self.receiver.sync(self.pk)
        report = self.receiver.receipt(self.pk)
        self.assertEqual(report["phase"], "space")
        self.assertTrue(report["recoverable"])
        self.assertEqual(self.store.manifest_paths(), [prior])
        self.store.limit = 400
        await self.receiver.sync(self.pk)
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "space")
        self.store.limit = 10 * CHUNK
        real = self.left.file_request
        async def broken(pk, path, *args):
            raw = await real(pk, path, *args)
            return raw if path == mesh.BACKUP else b"!" + raw[1:]
        with patch.object(self.left, "file_request", side_effect=broken):
            await self.receiver.sync(self.pk)
        self.assertEqual(self.receiver.receipt(self.pk)["phase"], "error")
        self.assertEqual(self.store.manifest_paths(), [prior])
        await self.receiver.sync(self.pk)
        doc = self.store.blob(self.sender.snapshot.spec["documents"]["materials"])
        doc.write_bytes(b"!" * doc.stat().st_size)
        bad = self.store.manifest_paths()[0]
        self.store.refresh()
        self.assertTrue(self.receiver.receipt(self.pk)["damaged"])
        with self.assertRaises(ValueError):
            restore(self.store, bad, self.temp / "bad")
        self.assertFalse((self.temp / "bad").exists())
        restore(self.store, prior, self.temp / "good")
        await self.receiver.sync(self.pk)
        self.assertFalse(self.receiver.receipt(self.pk)["damaged"])

    async def test_private_settings_photos_require_key_and_specific_consent_epoch(self):
        cfg = json.loads((self.two / "config.json").read_bytes())
        with Photos(self.two, cfg).database(create=True) as db:
            for dev in ["test", "other"]:
                db.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (dev, dev, 1, "manual", "camera", 1, "bed", "clear", 2, b"secret-photo"))
        self.assertFalse((await asyncio.to_thread(Snapshot, self.two, self.node)).spec["photos"])
        key = self.temp / "recovery.key"
        protect(self.two, key)
        key_file = self.two / KEY_FILE
        settings = json.loads(key_file.read_bytes())
        self.assertEqual(settings["photos"], {})
        # An existing 0.23 installation with explicit encrypted photo backup.
        settings["photos"]["test"] = "epoch-1"
        persist(key_file, settings)
        await self.rescan()
        self.assertEqual(len(self.sender.snapshot.beds), 1)
        for p in self.store.objects.iterdir():
            self.assertNotIn(b"secret-photo", p.read_bytes())
            self.assertNotIn(b"sensitive", p.read_bytes())
        source = self.store.manifest_paths()[0]
        wrong = self.temp / "wrong"
        persist(wrong, dict(node=self.node, key="a"*128))
        with self.assertRaises(InvalidTag):
            restore(self.store, source, self.temp / "partial", wrong)
        self.assertFalse((self.temp / "partial").exists())
        output = self.temp / "out"
        restore(self.store, source, output, key)
        private = output / "private-review"
        self.assertEqual(json.loads((private / "config.json").read_bytes()), cfg)
        with Photos(private, cfg).database() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT device FROM samples")], ["test"])
        photo = next(iter(self.sender.snapshot.beds))
        cfg["devices"][0]["bed_photo_opt_in"] = "changed"
        persist(self.two / "config.json", cfg)
        with self.assertRaises(ValueError):
            self.sender.snapshot.block(photo, 0)
        await self.rescan()
        self.assertEqual(self.sender.snapshot.spec["photos"], [])

    async def test_legacy_partial_and_update_gate(self):
        self.b.capable = False
        await self.left.pull(self.pk)
        peer = self.left.topology()["peers"][0]
        self.assertEqual(peer["support"], "unsupported")
        self.assertEqual(peer["devices"], [])
        self.assertNotIn("detail", peer)
        self.b.capable = True
        self.b.mode = "bad"
        self.assertTrue(await self.left.pull(self.pk))
        self.assertEqual(self.left.topology()["peers"][0]["support"], "unavailable")
        self.b.mode = "normal"
        await self.left.pull(self.pk)
        self.receiver.updates.data["scheduled"] = "manual"
        await self.receiver.tick()
        self.assertEqual(self.store.manifest_paths(), [])
        self.receiver.updates.data["scheduled"] = None
        await self.receiver.tick()
        self.assertTrue(self.store.manifest_paths())
