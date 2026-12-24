"""Dashboard views use isolated signed ASGI peers and disposable private stores."""
import asyncio
from contextlib import closing
import json
import sqlite3
import time
import unittest
import zlib
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Request

import mesh
import studio_report as report
import view_cache as vc
import test_mesh as fixtures
from test_mesh import B
from test_studio_report import hardware, record

FIRST = {"X-Lab-View": "first"}
SETTLE = {"X-Lab-View": "settle"}


class CachedViews(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.MeshTests.asyncSetUp(self)
        await fixtures.MeshTests.pair(self)
        self.pk = B.id
        self.cache = self.left.views
        await self.cache.start()
        self.addAsyncCleanup(self.cache.close)

    async def test_first_waiter_cancel_refresh_error_and_retry(self):
        pending, release = asyncio.Event(), asyncio.Event()
        reads = 0
        async def fetch(previous):
            nonlocal reads
            reads += 1
            pending.set()
            await release.wait()
            return b"complete"
        async def get(mode):
            return await self.cache.read(self.pk, "files", fetch, 10, mode)
        first = await asyncio.gather(*[get("first") for _ in range(12)])
        self.assertTrue(all(v.refreshing and v.record is None for v in first))
        await pending.wait()
        watcher = asyncio.create_task(get("settle"))
        await asyncio.sleep(0)
        watcher.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await watcher
        release.set()
        answers = await asyncio.gather(*[get("settle") for _ in range(8)])
        self.assertTrue(all(v.record.data == b"complete" and not v.stale for v in answers))
        self.assertEqual(reads, 1)
        broken = AsyncMock(side_effect=HTTPException(502))
        current = (await get("first")).record
        stale = await self.cache.read(self.pk, "files", broken, 10, "refresh")
        self.assertTrue(stale.refreshing and stale.stale)
        failed = await self.cache.read(self.pk, "files", broken, 10, "settle")
        self.assertTrue(failed.stale and not failed.refreshing)
        self.assertEqual(current, failed.record)
        self.assertTrue((await get("first")).stale)
        self.assertEqual(broken.await_count, 1)
        self.assertEqual(reads, 1)
        self.assertTrue((await get("refresh")).refreshing)
        self.assertFalse((await get("settle")).stale)
        self.assertEqual(reads, 2)

    async def test_last_progress_is_current_in_memory_without_writing_every_frame(self):
        room, pk, cache = self.left, self.pk, self.cache
        self.b.extra.update(kind="3d", state="RUNNING", progress=35, jobId="a"*24,
                            task="confidential", camera=True, readings={"temperature": 211})
        with patch.object(cache.store, "save", wraps=cache.store.save) as save:
            self.assertTrue(await room.pull(pk))
            await asyncio.gather(*cache.saves)
            self.b.extra["progress"] = 38
            self.assertTrue(await room.pull(pk))
            await asyncio.gather(*cache.saves)
            self.assertEqual(save.call_count, 1)
            room.reachable.clear()
            row, = room.devices(dashboard=True)
            self.assertEqual((row["progress"], row["lastState"]), (38, "RUNNING"))
            self.assertFalse(row["online"] or row["panels"] or row["printQueue"] or row.get("readings"))
            self.assertIsNone(row["task"])
            stamp, _ = cache.devices(pk)
            await cache.close()
            self.assertEqual(save.call_count, 2)
        fresh = mesh.Mesh(room.path, room.identity.copy(), room.persist)
        await fresh.views.start()
        self.addAsyncCleanup(fresh.views.close)
        self.assertEqual(fresh.views.devices(pk)[0], stamp)
        row, = fresh.devices(dashboard=True)
        self.assertEqual(row["progress"], 38)
        self.assertFalse(row["online"])

    async def test_clock_rollback_keeps_authenticated_library_and_devices_read_only(self):
        room, pk, cache = self.left, self.pk, self.cache
        self.b.extra.update(kind="3d", state="RUNNING", progress=42)
        self.assertTrue(await room.pull(pk))
        data = b'{"items":[{"id":"one"}]}'
        cache.save(pk, "materials", vc.Record(data, time.time(), True))
        await asyncio.gather(*cache.saves)
        with patch.object(vc.time, "time", return_value=time.time()-3600):
            item = await cache.lookup(pk, "materials")
            self.assertEqual(item.data, data)
            self.assertFalse(item.live)
            await cache.close()
            fresh = mesh.Mesh(room.path, room.identity.copy(), room.persist)
            await fresh.views.start()
            self.addAsyncCleanup(fresh.views.close)
            row, = fresh.devices(dashboard=True)
            self.assertEqual(row["progress"], 42)
            self.assertFalse(row["online"] or row["canReprint"])
            self.assertEqual((await fresh.views.lookup(pk, "materials")).data, data)
            fresh.deny_snapshot(pk, fresh.links[pk])
            self.assertIsNone(await fresh.views.lookup(pk, "materials"))
            self.assertEqual(fresh.devices(dashboard=True), [])

    async def test_offline_catalog_hints_require_confirmed_absence_in_current_scope(self):
        room, pk = self.left, self.pk
        self.assertTrue(await room.pull(pk))
        self.cache.save(pk, "timeline", vc.Record(b'{"items":[]}', time.time(), True))
        await self.cache.close()
        fresh = mesh.Mesh(room.path, room.identity.copy(), room.persist)
        self.addAsyncCleanup(fresh.views.close)
        await fresh.views.start()
        node, = fresh.snapshot_nodes()
        self.assertEqual(node.get("missingViews"), ["materials"])
        key = fresh.views.key(pk)
        self.assertNotIn((pk, "timeline", key), fresh.views.records)
        entry = fresh.links[pk]
        fresh.links[pk] = entry | {"cacheEpoch": "re-paired"}
        self.assertFalse(fresh.views.catalog_hints(pk))
        fresh.links[pk] = entry
        fresh.views.save(pk, "materials", vc.Record(b'{"items":[]}', time.time(), True))
        self.assertNotIn("missingViews", fresh.snapshot_nodes()[0])
        with patch.object(fresh.views.store, "_open", side_effect=sqlite3.OperationalError):
            self.assertFalse(fresh.views.store.missing_catalogs({pk: key}))

    async def test_peer_added_after_boot_indexes_optional_views_and_keeps_denials(self):
        room, cache, pk = self.left, self.cache, self.pk
        # Start before the pairing has arrived, as on a newly admitted member.
        entry = room.links.pop(pk)
        cache.forget(pk)
        await cache.start()
        room.links[pk] = entry
        self.assertTrue(await room.pull(pk))
        await asyncio.gather(*cache.saves)
        room.reachable.clear()
        self.assertEqual(room.snapshot_nodes()[0].get("missingViews"), ["materials", "timeline"])
        url = self.b.base + "/api/v1/materials"
        async with self.a.browser() as ui:
            # The request left the browser on a newer or older connectivity
            # frame. An absent optional view must not look like empty stock.
            reply = await ui.get(url, headers=FIRST)
            self.assertEqual(reply.status_code, 204)
            self.assertEqual(reply.content, b"")
            self.assertEqual(reply.headers.get("x-lab-view-missing"), "1")
            self.assertIn("no-store", reply.headers["cache-control"])
            self.assertEqual((await ui.get(url)).status_code, 503)
            cache.catalog_index.clear()
            with patch.object(cache.store, "_open", side_effect=sqlite3.OperationalError):
                self.assertEqual((await ui.get(url, headers=FIRST)).status_code, 503)
                self.assertFalse(cache.catalog_hints(pk))
            self.assertEqual((await ui.get(url, headers=FIRST)).status_code, 204)
            k = (pk, "materials", cache.key(pk))
            cache.failures[k] = (1, time.monotonic() + 2, True)
            self.assertEqual(room.snapshot_nodes()[0]["missingViews"], ["timeline"])
            denied = await ui.get(url, headers=FIRST)
            self.assertEqual(denied.status_code, 403)
            self.assertEqual(denied.headers.get("x-lab-view-denied"), "1")
            cache.failures.clear()
            cache.save(pk, "materials", vc.Record(b'{"items":[{"id":"roll","loaded":true}]}', time.time()))
            self.assertEqual(room.snapshot_nodes()[0]["missingViews"], ["timeline"])
            old = await ui.get(url, headers=FIRST)
            self.assertEqual(old.status_code, 200)
            self.assertFalse(old.json()["items"][0]["loaded"])
            self.assertIn("x-lab-snapshot", old.headers)

    async def test_offline_restart_safe_devices_and_pairing_scope(self):
        room, pk = self.left, self.pk
        self.b.extra.update(kind="3d", state="RUNNING", progress=48, task="private",
                            jobId="f"*24, readings={"a": 42}, camera=True)
        self.assertTrue(await room.pull(pk))
        self.cache.save(pk, "history/test", vc.Record(b'{"items":[]}', time.time(), True))
        await self.cache.close()
        db = self.cache.store.path
        self.assertNotIn(b"history/test", db.read_bytes())
        self.assertNotIn(b"RUNNING", db.read_bytes())
        fresh = mesh.Mesh(room.path, room.identity.copy(), room.persist)
        await fresh.views.start()
        self.addAsyncCleanup(fresh.views.close)
        self.assertFalse(fresh.connected(pk))
        self.assertEqual(fresh.devices(), [])
        row, = fresh.devices(dashboard=True)
        self.assertFalse(row["online"] or row["meshOnline"] or row["canReprint"])
        self.assertEqual(row["state"], "OFFLINE")
        self.assertEqual(row["lastState"], "RUNNING")
        self.assertEqual(row["progress"], 48)
        self.assertEqual(row["panels"], [])
        self.assertIsNone(row["printQueue"])
        self.assertNotIn("private", json.dumps(row))
        self.assertFalse(row.get("camera") or row.get("jobId") or row.get("readings"))
        self.assertEqual(fresh.shared_nodes(), [])
        call = AsyncMock()
        view = await fresh.views.read(pk, "history/test", call, 20, "first")
        self.assertTrue(view.record and view.stale and not view.refreshing)
        call.assert_not_awaited()
        entry = fresh.links[pk]
        fresh.identity["nodeId"] = "f"*32
        self.assertIsNone(await fresh.views.lookup(pk, "history/test"))
        fresh.identity.update(room.identity)
        fresh.studio.revoked.add(entry["node"])
        self.assertFalse(fresh.devices(dashboard=True))
        self.assertIsNone(await fresh.views.lookup(pk, "history/test"))
        fresh.studio.revoked.clear()
        fresh.links[pk] = entry | {"cacheEpoch":"re-paired"}
        self.assertIsNone(await fresh.views.lookup(pk, "history/test"))
        self.assertEqual(fresh.views.devices(pk), (0, None))
        fresh.links[pk] = entry
        fresh.change(dict(action="remove", id=pk, key=entry["key"], node=entry["node"]))
        with closing(sqlite3.connect(db)) as store:
            self.assertEqual(store.execute("SELECT count(*) FROM views").fetchone()[0], 0)

    async def test_offline_queue_is_scoped_read_only_and_never_contains_a_transfer_handle(self):
        from studio_queue_view import project
        room, pk = self.left, self.pk
        q = dict(generation="f"*32, revision=2, items=[dict(
            id=3, record=None, task="persist me", plate=1, seconds=42,
            upload="do not persist", token="do not persist", sourceDevice="bad")])
        self.b.extra.update(kind="3d", physical="b"*64, state="IDLE")
        with patch.object(self.b.db, "print_queues", return_value={"test": q}) as read:
            self.assertTrue(await room.pull(pk))
            read.return_value = {"test": dict(q, revision=1, items=[])}
            self.assertTrue(await room.pull(pk))
        await self.cache.close()
        self.assertNotIn(b"persist me", self.cache.store.path.read_bytes())
        fresh = mesh.Mesh(room.path, room.identity.copy(), room.persist)
        await fresh.views.start()
        self.addAsyncCleanup(fresh.views.close)
        row, = project(fresh.devices(dashboard=True), fresh.identity["nodeId"])
        view = row["printQueue"]
        self.assertTrue(view["readOnly"] and view["snapshotAt"])
        self.assertEqual(view["items"][0]["task"], "persist me")
        self.assertEqual(view["items"][0]["sourceDevice"], row["id"])
        self.assertNotIn("do not persist", json.dumps(view))
        fresh.studio.revoked.add(fresh.links[pk]["node"])
        self.assertFalse(fresh.devices(dashboard=True))

    async def test_revoked_while_waiting_never_repopulates(self):
        pending, release = asyncio.Event(), asyncio.Event()
        async def work(_):
            pending.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass
            return b"late response"
        waiter = asyncio.create_task(self.cache.read(self.pk, "materials", work, 10, "settle"))
        await pending.wait()
        entry = self.left.links[self.pk]
        self.left.change(dict(action="remove", id=self.pk, key=entry["key"], node=entry["node"]))
        release.set()
        self.assertIsNone((await waiter).record)
        self.assertFalse(self.cache.pending or self.cache.records)
        self.assertIsNone(await self.cache.lookup(self.pk, "materials"))

    async def test_identical_checks_advance_freshness_without_rewriting_disk(self):
        cache, pk = self.cache, self.pk
        start = time.time() - vc.CHECKPOINT - 20
        with patch.object(cache.store, "save", wraps=cache.store.save) as persist:
            for i in range(5):
                cache.save(pk, "materials", vc.Record(b"first", start + i, True))
                await asyncio.gather(*cache.saves)
            self.assertEqual(persist.call_count, 1)
            self.assertEqual((await cache.lookup(pk, "materials")).stamp, start + 4)
            cache.save(pk, "materials", vc.Record(b"first", start + vc.CHECKPOINT, True))
            await asyncio.gather(*cache.saves)
            self.assertEqual(persist.call_count, 2)
            for i in range(80):
                cache.save(pk, "materials", vc.Record(str(i).encode(), time.time(), True))
            self.assertEqual(len(cache.saves), 1)
            cache.disconnect(pk)
            await asyncio.gather(*cache.saves)
            self.assertEqual(persist.call_count, 3)
            cache.records.clear()
            restored = await cache.lookup(pk, "materials")
            self.assertEqual(restored.data, b"79")
            self.assertFalse(restored.live)

    async def test_quota_corruption_expiry_and_full_disk(self):
        c, pk = self.cache, self.pk
        with patch.object(vc, "MAX_KEYS", 2):
            for i in range(3):
                c.save(pk, f"v{i}", vc.Record(b"sample", time.time(), True))
                await asyncio.gather(*c.saves)
            self.assertEqual(len(c.records), 2)
            self.assertIsNone(await c.lookup(pk, "v0"))
        with closing(sqlite3.connect(c.store.path)) as db, db:
            db.execute("UPDATE views SET body=zeroblob(length(body))")
        c.records.clear()
        self.assertIsNone(await c.lookup(pk, "v1"))
        for stamp in (time.time()+60, time.time()-vc.MAX_AGE-1):
            c.save(pk, "old", vc.Record(b"expired", stamp))
            self.assertIsNone(await c.lookup(pk, "old"))
        with patch.object(vc.shutil, "disk_usage") as disk:
            disk.return_value.free = 1
            c.save(pk, "volatile", vc.Record(b"in memory", time.time(), True))
            await asyncio.gather(*c.saves)
            self.assertEqual((await c.lookup(pk, "volatile")).data, b"in memory")
            c.records.clear()
            self.assertIsNone(await c.lookup(pk, "volatile"))

    async def test_only_safe_dashboard_reads_are_cached(self):
        room, pk, node = self.left, self.pk, self.b.local["nodeId"]
        private = dict(jobId="d"*24, progress=37, printer="A1", device="test", nodeId=node)
        calls = []
        @self.b.dashboard.get("/api/v1/print-history")
        async def history(req: Request):
            calls.append(req.scope.get(mesh.CALLER))
            return await vc.respond(req, dict(items=[dict(private, id=i, open=i==2) for i in (1,2)]))
        @self.b.dashboard.get("/api/v1/materials")
        async def materials(req: Request):
            return await vc.respond(req, dict(nodeId=node, items=[dict(id="roll", loaded=True)]))
        @self.b.dashboard.get("/api/v1/print-timeline")
        async def timeline(req: Request):
            return await vc.respond(req, dict(nodeId=node, items=[dict(device="test", open=True)]))
        base = self.b.base + "/api/v1/"
        url = base + "print-history?device=test&limit=10"
        async with self.a.browser() as ui:
            first = await ui.get(url, headers=FIRST)
            self.assertEqual(first.headers.get("x-lab-refreshing"), "1")
            fresh = await ui.get(url, headers=SETTLE)
            self.assertEqual(len(fresh.json()["items"]), 2)
            self.assertNotIn("x-lab-snapshot", fresh.headers)
            for _ in range(3):
                self.assertEqual((await ui.get(url, headers=FIRST)).json(), fresh.json())
            self.assertEqual(calls, [fixtures.A.id])
            self.assertEqual((await ui.get(base+"materials", headers=SETTLE)).status_code, 200)
            self.assertEqual((await ui.get(base+"print-timeline?days=7", headers=SETTLE)).status_code, 200)
            room.reachable.clear()
            old = await ui.get(url, headers=FIRST)
            self.assertIn("x-lab-snapshot", old.headers)
            self.assertEqual([i["id"] for i in old.json()["items"]], [1])
            self.assertEqual((await ui.get(base+"print-timeline?days=7", headers=FIRST)).json()["items"], [])
            self.assertFalse((await ui.get(base+"materials", headers=FIRST)).json()["items"][0]["loaded"])
            for invalid in [url+"&before=3", url+"&device=test", base+"devices/test/live", base+"print-history/1"]:
                self.assertEqual((await ui.get(invalid, headers=FIRST)).status_code, 503, invalid)
            denied = await ui.post(self.b.base+"/manage/reprint/queue", json={}, headers=FIRST)
            self.assertEqual(denied.status_code, 503)
            self.assertEqual(calls, [fixtures.A.id])
        request = Request(dict(type="http", method="GET", headers=[(b"x-lab-view",b"first")],
                               query_string=b"device=test&limit=10", **{"labtender.mcp": True}))
        self.assertIsNone(await self.cache.proxy(pk, "/api/v1/print-history", request))

    async def test_verified_denial_purges_only_its_slot_including_after_restart(self):
        room, pk, node = self.left, self.pk, self.b.local["nodeId"]
        denied = False

        @self.b.dashboard.get("/api/v1/materials")
        async def supplies(req: Request):
            if denied:
                raise HTTPException(403)
            return await vc.respond(req, dict(nodeId=node, items=[dict(id="roll", loaded=True)]))

        url = self.b.base + "/api/v1/materials"
        self.cache.save(pk, "other", vc.Record(b"other", time.time(), True))
        async with self.a.browser() as ui:
            self.assertEqual((await ui.get(url, headers=SETTLE)).status_code, 200)
            await asyncio.gather(*self.cache.saves)
            key = self.cache.key(pk)
            self.assertIsNone(self.cache.store.read("another-peer", "materials", key))
            self.cache.store.discard_slot("another-peer", "materials", key)
            self.assertTrue(self.cache.store.read(pk, "materials", key))
            denied = True
            await ui.get(url, headers={"X-Lab-View": "refresh"})
            refusal = await ui.get(url, headers=SETTLE)
            self.assertEqual(refusal.status_code, 403)
            self.assertEqual(refusal.headers.get("x-lab-view-denied"), "1")
            self.assertEqual((await ui.get(url, headers=FIRST)).status_code, 403)
            self.assertIsNone(await self.cache.lookup(pk, "materials"))
            self.assertTrue(await self.cache.lookup(pk, "other"))
        await self.cache.close()
        fresh = mesh.Mesh(room.path, room.identity.copy(), room.persist)
        await fresh.views.start()
        self.addAsyncCleanup(fresh.views.close)
        self.assertIsNone(await fresh.views.lookup(pk, "materials"))
        self.assertEqual((await fresh.views.lookup(pk, "other")).data, b"other")

    async def test_conditional_transfer_does_not_replace_good_data_with_partial(self):
        pk = self.pk
        first = dict(nodeId=self.b.local["nodeId"], items=[dict(id="demo", loaded=True)]*300)
        packed = []
        @self.b.dashboard.get("/api/v1/materials")
        async def catalogs(req: Request):
            response = await vc.respond(req, first)
            packed.append((response.media_type, len(response.body)))
            return response
        raw = await self.left.file_request(pk, "/api/v1/materials", 1024**2, compact=True)
        same = await self.left.file_request(pk, "/api/v1/materials", 1024**2, compact=True, previous=raw)
        self.assertEqual(json.loads(same), first)
        self.assertEqual(packed[0][0], vc.PACKED)
        self.assertLess(packed[0][1], len(raw)//3)
        self.assertEqual(packed[1], (vc.SAME, 64))
        for corrupt in [b"", zlib.compress(raw)+b"x", zlib.compress(raw)[:-1], zlib.compress(raw*2)]:
            with self.assertRaises(HTTPException):
                vc.unpack(vc.PACKED, corrupt, raw, len(raw))
        with self.assertRaises(HTTPException):
            vc.unpack(vc.SAME, b"wrong", raw, len(raw))
        for data in [first | {"nodeId":"c"*32}, first | {"partial":True}, first | {"error":"busy"}]:
            with self.assertRaises(ValueError):
                vc.projection("materials", json.dumps(data).encode(), first["nodeId"])

    async def test_sources_deduplicate_and_recompute_when_offline(self):
        record(self.a.db, 1000, 1060, device="same")
        record(self.b.db, 1000, 1060, device="same")
        record(self.b.db, 2000, 2100, device="same")
        bad = False
        @self.b.dashboard.get(mesh.REPORT)
        async def source(req: Request):
            data = report.local(self.b.db, hardware("same"))
            data.incomplete = bad
            return await vc.respond(req, data)
        now = time.time()
        async def load(mode, month=0):
            with patch.object(report.time, "time", return_value=now):
                return await report.report(self.a.db, hardware("same"), self.left, month, 0, mode=mode)
        good = await load("settle")
        self.assertEqual(good["hosts"], 2)
        self.assertEqual(good["sync"]["snapshots"], 0)
        bad = True
        self.assertEqual((await load("refresh"))["sync"]["refreshing"], 1)
        failed = await load("settle")
        self.assertEqual(failed["sync"]["snapshots"], 1)
        self.assertEqual(failed["periods"]["all"], good["periods"]["all"])
        self.left.reachable.clear()
        offline = await load("first", 1500)
        self.assertEqual(offline["offline"], 1)
        self.assertEqual(offline["hosts"], 2)
        self.assertEqual(offline["sync"]["snapshots"], 1)
        self.assertEqual(offline["periods"]["all"], good["periods"]["all"])
        self.assertLess(offline["periods"]["month"]["finished"], good["periods"]["month"]["finished"])
        live_only = await load(None)
        self.assertEqual(live_only["hosts"], 1)
        self.assertNotIn("sync", live_only)

    async def test_known_printer_without_first_report_does_not_certify_zero(self):
        room, pk = self.left, self.pk
        room.reachable.clear()
        async def load():
            _, state = await report.sources_for(self.a.db, {}, room, mode="first")
            return state["sync"]

        self.cache.observe(pk, [dict(id="test", kind="photo", name="Photo")], time.time())
        self.assertNotIn("missingReports", await load())
        self.cache.observe(pk, [dict(id="test", kind="3d", name="A1")], time.time())
        self.assertEqual((await load())["missingReports"], 1)
        room.deny_snapshot(pk, room.links[pk])
        self.assertNotIn("missingReports", await load())

    async def test_repeated_short_connections_fill_all_views_and_later_pages(self):
        await self._short_windows(restart=False)

    async def test_cold_receiver_resumes_between_every_read_then_revalidates(self):
        await self._short_windows(restart=True)

    async def _short_windows(self, *, restart):
        from urllib.parse import parse_qs
        room, pk, cache = self.left, self.pk, self.cache
        link = room.links[pk]
        node = link["node"]
        cache.observe(pk, [dict(id="test", kind="3d", name="A1")], time.time())
        calls = []
        async def fetch(peer, path, limit, *, query="", **kw):
            calls.append(path)
            if path == mesh.REPORT:
                return report.local(self.b.db, {}).model_dump_json().encode()
            data = dict(nodeId=node, items=[])
            if path.endswith("print-history"):
                high = int(parse_qs(query).get("before", [28])[0])
                ids = list(range(high - 1, 0, -1))
                data.update(more=len(ids) > 10,
                            items=[dict(id=i, nodeId=node, device="test") for i in ids[:10]])
            return json.dumps(data).encode()

        width = 1 if restart else 2
        with patch.object(room, "files", None), patch.object(room, "file_request", side_effect=fetch):
            for turn in range(6 // width):
                # Each window ends immediately after one or two successful reads.
                # A fixed-order loop never gets beyond materials and timeline.
                if turn and restart:
                    await cache.close()
                    room.views = cache = vc.Views(room, room.path.parent)
                    self.addAsyncCleanup(cache.close)
                    await cache.start()
                    self.assertEqual(cache.devices(pk)[1][0]["id"], "test")
                cache.disconnect(pk)
                until = len(calls) + width
                original = cache.save
                def save(*args):
                    original(*args)
                    if len(calls) == until:
                        room.reachable.clear()
                room.reachable[pk] = time.monotonic()
                with patch.object(cache, "save", side_effect=save):
                    await cache.replicate(pk, link)
                self.assertLessEqual(len(calls), until)
        for slot in ("materials", "timeline", "report", "history/test", "archive/test/18", "archive/test/8"):
            self.assertIsNotNone(await cache.lookup(pk, slot), slot)
        self.assertEqual(len(calls), 6)
        self.assertFalse(any(cache.unfinished.values()))
        if restart:
            await cache.close()
            room.views = cache = vc.Views(room, room.path.parent)
            self.addAsyncCleanup(cache.close)
            await cache.start()
            self.assertFalse((await cache.lookup(pk, "archive/test/8")).live)
            room.reachable[pk] = time.monotonic()
            with patch.object(room, "files", None), patch.object(room, "file_request", side_effect=fetch):
                await cache.replicate(pk, link)
            self.assertEqual(len(calls), 12)
            for name in ("materials", "timeline", "report", "history/test", "archive/test/18", "archive/test/8"):
                self.assertTrue((await cache.lookup(pk, name)).live, name)
        room.deny_snapshot(pk, link)
        self.assertFalse(cache.unfinished)
        self.assertFalse(cache.restored)
        self.assertIsNone(await cache.lookup(pk, "archive/test/8"))

    async def test_durable_slots_survive_age_and_cache_pressure(self):
        c, pk = self.cache, self.pk
        stamp = time.time() - 400 * 86400
        with patch.object(vc, "MAX_KEYS", 2), patch.object(vc, "MAX_SIZE", 15):
            for name in ("files", "materials", "timeline", "report", "history/test"):
                c.save(pk, name, vc.Record(b'{"items":[]}', stamp))
            await asyncio.gather(*c.saves)
            c.records.clear()
            for name in ("files", "materials", "timeline", "report", "history/test"):
                self.assertEqual((await c.lookup(pk, name)).stamp, stamp)
