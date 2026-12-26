"""Complete, encrypted studio index, byte recovery, retention and page identity."""
import asyncio
import hashlib
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_studio_devices import StudioLab
from studio_catalog import row_id
from studio_plans import Conflict


def models(db):
    values = [(b"solid fixture\nendsolid", "plate.stl", "[1]"), (b"simple-file"*45000, "notes.txt", "[]"),
              (b"do not revive", "retired.txt", "[]")]
    for i, (raw, name, plates) in enumerate(values):
        sha = hashlib.sha256(raw).hexdigest()
        db.execute("INSERT INTO slice_files VALUES(?,?)", (sha, raw))
        db.execute("INSERT INTO model_projects VALUES(?,?,?,?,?)", (sha, name, "STL", plates, time.time()))
        if i == 2:
            db.execute("INSERT INTO file_info VALUES(?,'',?)", (sha, int(time.time())))
    db.commit()
    return {hashlib.sha256(d).hexdigest(): d for d, _, _ in values}


def goods():
    return {"items": [dict(id=tag, name="PLA", identified=True, deviceId="test", slot=str(i),
                            loaded=True, lastSeen=71, type="PLA", remaining=82)
                       for i, tag in enumerate(("a"*24, "b"*24))], "ribbons": []}


class TestCatalog(StudioLab):
    async def test_clock_rollback_requires_restaging_without_losing_partial_content(self):
        from studio_store import encode, BLOCK
        a, _, c = await self.devices()
        raw = b"x" * BLOCK + b"end"
        sha = hashlib.sha256(raw).hexdigest()
        req = dict(epoch=c.state.epoch, ref=dict(sha=sha, size=len(raw)))
        send = c.content.receive
        await send(a.me, "stage", req)
        await send(a.me, "piece", dict(req, index=0, block=encode(raw[:BLOCK])))
        last = dict(req, index=1, block=encode(raw[BLOCK:]))
        with patch.object(time, "time", return_value=time.time()-50):
            with self.assertRaises(Conflict):
                await send(a.me, "piece", last)
            self.assertFalse(c.vault.has(sha))
            response = await send(a.me, "stage", req)
            self.assertEqual(list(response["parts"]), [0])
            await send(a.me, "piece", last)
            await send(a.me, "finish", req)
        self.assertEqual(c.vault.read(sha), raw)

    async def test_fast_archived_inventory_cannot_unload_live_roll_or_erase_its_reading(self):
        a, _, c = await self.devices()
        now = time.time()
        local = goods()
        live, other = local["items"]
        live.update(remaining=60, remainingAt=now, lastSeen=now)
        saved = live | dict(remaining=85, remainingAt=now+100, lastSeen=now+100, device="A1",
                            slot="remote", physical=self.key, origin=a.me, generation="old")
        record = dict(value=saved, id="a"*64, observed=now+100)
        with patch.object(c.catalog, "records", return_value=[record]):
            projected = c.catalog.materials(local)["items"]
            self.assertEqual(projected, [live, other])
            live.update(remaining=None, remainingAt=None)
            first, second = c.catalog.materials(local)["items"]
            self.assertEqual((first["remaining"], first["slot"], first["loaded"]), (85, live["slot"], True))
            saved["remaining"] = 101
            self.assertIsNone(c.catalog.materials(local)["items"][0]["remaining"])
            self.assertNotIn("studioNode", first)
            self.assertEqual(second, other)
            self.assertIsNone(live["remaining"])

    async def test_preexisting_deletions_survive_sync_and_do_not_hide_an_independent_upload(self):
        a, b, c = await self.devices()
        sha = next(iter(models(b.history.connection())))
        db = a.history.connection()
        db.execute("INSERT INTO studio_tombstones VALUES(?,100)", (sha,))
        db.commit()
        removed = "c" * 32
        with a.reprints.photos.database(create=True) as photos:
            photos.execute("INSERT INTO sample_tombstones VALUES(?,100)", (removed,))
        await a.catalog.tick()
        self.assertTrue(c.catalog.samples(a.me)[removed]["deleted"])
        self.assertNotIn(sha, c.content.entries())
        self.assertEqual(sum(r["type"] == "trash" and r["deleted"] for r in c.state.records.values()), 2)
        await b.catalog.tick()
        self.assertIn(sha, c.content.entries())
        self.assertEqual(c.catalog.files()[sha]["source"], b.me)
        previous = c.state.slot
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertEqual(c.state.slot, previous)

    async def test_retired_connections_preserve_rolls_events_and_cards_without_duplicating_reports(self):
        import studio_report
        a, b, _ = await self.devices()
        db = a.history.connection()
        db.execute("UPDATE prints SET device='retired'")
        db.commit()
        legacy = goods()
        for roll in legacy["items"]:
            roll["deviceId"] = "retired"
        a.catalog.inventory = SimpleNamespace(response=lambda: legacy)
        await a.catalog.tick()
        rows = b.catalog.materials(dict(items=[], ribbons=[]))["items"]
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(r["loaded"] for r in rows))
        self.assertFalse(b.catalog.records("slot"))
        self.assertFalse(b.catalog.physical(rows[0]["deviceId"]))
        node = a.log.cards[a.me]["node"]
        event = b.catalog.resolve(node, "retired", 1)
        self.assertTrue(event)
        self.assertFalse(b.catalog.resolve(node, "other", 1))
        self.assertFalse(b.catalog.resolve(node, "retired"))
        local = a.history.timeline({"retired"}, 0)
        self.assertEqual([r["id"] for r in a.catalog.timeline(local, 0)["items"]], [event["id"]])
        self.wire("a", "a")
        sources, _ = await studio_report.sources_for(a.history, {}, a.room)
        self.assertEqual(sum(len(s.rows) for s in sources), 1)

    async def test_receiver_clock_skew_is_bounded_by_direct_authenticated_sample(self):
        import mesh
        a, _, c = await self.devices()
        node = a.room.identity["nodeId"]
        revision = c.state.devices[self.key]["revision"]
        now = time.time()
        tick = time.monotonic()
        row = dict(id="test", name="A1", kind="3d", online=True, physical=self.key,
                   studioRevision=revision, updated=now + .013, state="IDLE", canReprint=True)
        quality = dict(stamp=now + .040, received=now, seen=tick, delay=0, gaps=0)

        def view(source=node, changes=None, q=quality, via=None, direct=True):
            rows = [row | (changes or {})]
            def sources(*, dashboard):
                self.assertTrue(dashboard)
                return [(source, "Pi", True, rows, via, q if direct else None)]

            room = SimpleNamespace(links={"p": dict(node=source)},
                                   views=SimpleNamespace(devices=lambda pk: (0, [])),
                                   device_sources=sources)
            with patch.object(mesh.time, "time", return_value=now):
                remote = mesh.Mesh.devices(room, dashboard=True)
                return c.catalog.dashboard([], remote, "Mac")[0]

        live = view()
        self.assertTrue(live["online"])
        self.assertEqual(live["state"], "IDLE")
        self.assertFalse(live["canReprint"])
        self.assertLessEqual(live["updated"], now)
        for bad in [dict(q=None), dict(q=quality | dict(interrupted=True)),
                    dict(via="relay", direct=False), dict(source="unknown"),
                    dict(q=quality | dict(stamp=now + .251)),
                    dict(q=quality | dict(stamp=now + .012)),
                    dict(q=quality | dict(received=now + .005)),
                    dict(changes=dict(studioRevision=revision + 1)),
                    dict(changes=dict(online=False)), dict(changes=dict(updated=now - 45)),
                    dict(changes=dict(updated=now - 1), q=quality | dict(seen=tick - 10.01))]:
            with self.subTest(bad=bad):
                self.assertFalse(view(**bad)["online"])
        self.assertTrue(view(changes=dict(updated=now - 1))["online"])
        self.assertEqual(row["updated"], now + .013)

    async def test_lost_poll_hides_control_before_membership_expires(self):
        a, b, c = await self.devices()
        self.assertTrue(a.printers[0].studio_guarded)
        stamp = int(time.time()) - 5
        node = a.room.identity["nodeId"]
        row = dict(id="@"+node+":test", name="A1", kind="3d", meshNode=node, meshOnline=True,
                   studioRevision=c.state.devices[self.key]["revision"],
                   online=True, updated=stamp, state="RUNNING", canReprint=True, physical=self.key)
        def read(age, interrupted=False):
            item = dict(row, meshQuality=dict(age=age, interrupted=interrupted))
            return c.catalog.dashboard([], [item], "Mac")[0]
        self.assertTrue(read(0)["online"])
        for wrong in [dict(meshNode="other"), dict(studioRevision=0), dict(state=None)]:
            self.assertFalse(c.catalog.dashboard([], [row | wrong], "Mac")[0]["online"])
        self.assertFalse(read(0)["canReprint"])  # no cutover yet
        row.update(updated=stamp + 3)
        self.assertTrue(read(0)["online"])
        for old in [read(1, True), read(15), c.catalog.dashboard([], [], "Mac")[0]]:
            self.assertFalse(old["online"] or old["canReprint"])
            self.assertEqual(old["connection"], "stale")
            self.assertEqual(old["updated"], stamp + 3)
            self.assertEqual(old["lastState"], "RUNNING")
        self.assertTrue(read(0)["online"])

    async def test_records_and_bytes(self):
        a, b, c = await self.devices()
        expected = models(a.history.connection())
        a.catalog.inventory = SimpleNamespace(response=goods)
        await a.catalog.tick()
        await b.content.tick()
        await c.content.tick()
        for n in (a, b, c):
            data = n.catalog.page(self.key)
            self.assertEqual(len(data["items"]), 1)
            row = data["items"][0]
            self.assertEqual(row["state"], "CANCELLED")
            self.assertTrue(row["archived"])
            self.assertEqual(len(n.catalog.reports().rows), 1)
            self.assertEqual(len(n.catalog.materials(dict(items=[], ribbons=[]))["items"]), 2)
            self.assertEqual(len(n.catalog.library([])), 4)
            self.assertEqual(len(n.catalog.organization({})["trash"]), 1)
            self.assertGreater(row["id"], 1 << 48)
            self.assertEqual(n.catalog.archive(row["id"]).info["sha256"], row["slice"]["sha256"])
            self.assertEqual(n.catalog.resolve(a.log.active[a.me]["node"], "test", 1)["id"], row["id"])
        self.wire("b", "b")
        for sha, raw in expected.items():
            self.assertEqual(await b.content.read(sha), raw)
        self.assertEqual(b.content.diagnostics()["replicas"]["missing"], [])
        rev = b.state.slot
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertEqual(a.state.slot, rev)

    async def test_diagnostics_and_inventory_do_not_require_a_route_to_the_author(self):
        a, b, c = await self.devices()
        models(a.history.connection())
        a.catalog.inventory = SimpleNamespace(response=goods)
        await a.catalog.tick()
        for node in (b, c):
            await node.content.tick()
        self.wire("a", "a")
        self.wire("b", "bc")
        self.wire("c", "bc")
        await c.revoke(a.me)
        async with self.hosts["b"].browser() as browser:
            before = (await browser.get("/manage/studio/migration")).json()
            self.assertEqual(before["admitted"], 2)
            self.assertEqual(before["history"], 1)
            self.assertEqual(before["counts"]["material"], 2)
            self.assertEqual(before["files"], 4)
            self.assertEqual(before["trash"], 1)
            self.assertTrue(before["devices"][0]["rotation"])
            self.assertEqual({x["type"] for x in before["missing"]}, {"device"})
            self.assertNotIn(self.row["code"], json.dumps(before))
            self.assertNotIn(self.row["serial"], json.dumps(before))
            after = (await browser.get("/manage/studio/migration")).json()
            self.assertEqual(before, after)
        self.assertIn(a.log.cards[a.me]["node"], b.catalog.covered_inventories())
        self.assertEqual(b.catalog.physical("@" + a.log.cards[a.me]["node"] + ":studio_" + self.key[:32]), self.key)
        self.assertIsNone(b.peer(a.me))

    async def test_approved_local_backup_repairs_a_missing_original_with_both_peers_offline(self):
        from replication import identity
        a, b, c = await self.devices()
        expected = models(a.history.connection())
        sha = next(iter(expected))
        await a.catalog.tick()
        ref = b.content.entries()[sha]
        link = b.room.links[b.peer(a.me)]
        source = identity(link)
        self.wire("b", "b")
        store = SimpleNamespace(authorized=lambda k: k == source, held_uploads={}, datasets={},
            library={source: [dict(sha256=sha, size=ref["size"])]}, read=lambda spec, key: b"bad")
        with patch.object(b.room, "replication", SimpleNamespace(store=store)), patch.object(b, "call", AsyncMock()) as calls:
            with self.assertRaises(Conflict):
                await b.content.fetch(ref)
            self.assertFalse(b.vault.has(sha))
            store.read = lambda spec, key: expected[key]
            store.authorized = lambda k: False
            with self.assertRaises(Conflict):
                await b.content.fetch(ref)
            store.authorized = lambda k: k == source
            self.assertEqual(await b.content.read(sha), expected[sha])
            self.assertTrue(b.vault.has(sha))
            calls.assert_not_awaited()

    async def test_slow_original_does_not_stall_healthy_replica_or_mix_partial_blocks(self):
        a, b, c = await self.devices()
        expected = models(a.history.connection())
        sha = list(expected)[1]
        await a.catalog.tick()
        await c.content.tick()
        b.content.peers = {a.me: {"checked": {sha}}}
        original = b.call
        requests = []
        cancelled = asyncio.Event()
        async def stalled(who, method, data, **kw):
            if method == "read":
                requests.append((who, data["index"]))
                if who == a.me:
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()
            return await original(who, method, data, **kw)
        with patch.object(b, "call", stalled):
            raw = await asyncio.wait_for(b.content.read(sha), 4)
        self.assertEqual(raw, expected[sha])
        self.assertTrue(cancelled.is_set())
        self.assertEqual(requests, [(a.me, 0), (c.me, 0), (c.me, 1)])

    async def test_retired_printer_history_is_archived_without_creating_a_control_path(self):
        a, b, c = await self.devices()
        db = a.history.connection()
        db.execute("UPDATE prints SET device='retired-unit'")
        db.commit()
        await a.catalog.tick()
        self.assertEqual(len(c.state.devices), 1)
        row, = c.catalog.page()["items"]
        self.assertNotEqual(row["physical"], self.key)
        self.assertIsNone(c.devices.local_key(row["device"]))
        self.assertEqual(len(c.catalog.timeline({"items": []}, 0)["items"]), 1)
        self.assertEqual(len(c.catalog.reports().rows), 1)
        self.assertFalse(c.state.attempts)

    async def test_partial_repair_retries_without_a_foreground_read(self):
        from unittest.mock import patch
        a,b,c=await self.devices()
        files=models(a.history.connection())
        lost=next(iter(files))
        a.catalog.inventory=SimpleNamespace(response=goods)
        await a.catalog.tick()
        self.assertEqual(c.catalog.covered_inventories(), {a.log.active[a.me]["node"]})
        call=c.call
        async def fault(who, method, body, **options):
            if method == "read" and body["ref"]["sha"] == lost:
                return None
            return await call(who,method,body,**options)
        with patch.object(c,"call",fault):
            await c.content.tick()
        self.assertEqual(c.content.diagnostics()["replicas"]["missing"], [lost])
        self.assertFalse(c.vault.has(lost))
        self.assertEqual(c.content.retries[lost][1], 2)
        self.assertLessEqual(c.content.not_before, c.content.retries[lost][0])
        c.reconnected()
        await c.content.tick()
        self.assertEqual(c.content.diagnostics()["replicas"]["missing"], [])
        self.assertTrue(c.vault.has(lost))
        self.assertEqual(c.vault.read(lost), files[lost])
        self.assertFalse(c.content.retries)
        a.catalog.inventory=SimpleNamespace(response=lambda: dict(items=[dict(id="orphan")],ribbons=[]))
        a.catalog.retry_at=0
        await a.catalog.tick()
        self.assertFalse(c.catalog.covered_inventories())

    async def test_legacy_attachment_retains_origin_and_repaired_bytes(self):
        a, b, c = await self.devices()
        ref = await a.content.save(b"Q" * 500000)
        uid = row_id(a.log.group, "old-document", a.me)
        entry = dict(id=uid, type="attachment", observed=999, previous=0, scope="borrowed",
                     files=[ref], value=dict(file=dict(sha256=ref["sha"], uses=[dict(filename="note")])),
                     deleted=False)
        await a.catalog.commit([entry], "3"*64)
        await c.content.tick()
        sha = ref["sha"]
        self.assertEqual(len(await c.content.read(sha)), ref["size"])
        c.vault.discard(sha)
        c.content.checked.discard(sha)
        c.vault.stage(sha, 0, b"mismatch")
        with self.assertRaises(Conflict):
            await c.content.fetch(ref)
        self.assertFalse(c.vault.has(sha))
        await c.content.fetch(ref)
        self.assertTrue(c.vault.has(sha))
        await c.revoke(a.me)
        self.assertTrue(c.vault.has(sha))
        imported, = c.catalog.records("attachment")
        self.assertEqual(imported["scope"], "studio")
        self.assertEqual(imported["source"], a.me)
        self.assertEqual(c.state.imported[uid]["source"], a.me)
        self.assertEqual(entry["scope"], "borrowed")
        self.assertEqual(await c.content.read(sha), b"Q" * 500000)


    async def test_partial_history_and_timeline_use_same_ids_after_resume(self):
        from unittest.mock import patch
        a,b,c = await self.devices()
        await a.catalog.tick()
        before = c.catalog.page(self.key)
        self.assertFalse(before["partial"])
        generation = a.history.studio_source("test")[0]
        stream = row_id(a.log.group, "catalog", a.me, generation)
        rows = [dict(id=row_id(a.log.group, "mark", i), type="directory", value=dict(holds={}),
                     observed=123, previous=0, scope="studio", files=[], deleted=False) for i in range(201)]
        submit = a.submit
        batches = 0
        async def interrupt(kind, body):
            nonlocal batches
            batches += 1
            if batches == 2:
                raise Conflict("second page dropped")
            return await submit(kind, body)
        with patch.object(a, "submit", side_effect=interrupt), self.assertRaises(Conflict):
            await a.catalog.commit(rows, stream, dict(generation=generation, devices=[self.key]))
        self.assertTrue(c.catalog.page(self.key)["partial"])
        self.assertEqual(c.catalog.page(self.key)["items"], before["items"])
        self.assertNotIn(rows[-1]["id"], c.state.records)
        await a.catalog.commit(rows[200:], stream, dict(generation=generation, devices=[self.key]))
        self.assertFalse(c.catalog.page(self.key)["partial"])
        self.wire("c", "c")
        summary = c.catalog.timeline({"items": [], "error": True}, 0)
        self.assertEqual([r["id"] for r in summary["items"]], [r["id"] for r in before["items"]])
        self.assertEqual(summary["covered"], [self.key])
        self.assertTrue(summary["partial"])
        self.assertFalse(summary["error"])

    async def test_damaged_original_visible_until_bytes_reappear(self):
        from unittest.mock import patch
        a,b,c = await self.devices()
        expected = models(a.history.connection())
        with patch.object(a.history, "original", return_value=None):
            await a.catalog.tick()
        self.assertTrue(expected.keys() <= c.catalog.files().keys())
        self.assertTrue(expected.keys() <= set(c.content.diagnostics()["replicas"]["missing"]))
        self.assertFalse(any(c.vault.has(sha) for sha in expected))
        a.catalog.retry_at = 0
        await a.catalog.tick()
        await c.content.tick()
        for sha, raw in expected.items():
            self.assertEqual(await c.content.read(sha), raw)
        self.assertFalse(c.content.diagnostics()["replicas"]["missing"])
