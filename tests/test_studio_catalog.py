"""Complete, encrypted studio index, byte recovery, retention and page identity."""
import hashlib
import time
from types import SimpleNamespace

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
    async def test_lost_poll_hides_control_before_membership_expires(self):
        a, b, c = await self.devices()
        self.assertTrue(a.printers[0].studio_guarded)
        stamp = int(time.time()) - 5
        row = dict(id="@other:test", name="A1", kind="3d", meshNode="other", meshOnline=True,
                   online=True, updated=stamp, state="RUNNING", canReprint=True, physical=self.key)
        def read(age, interrupted=False):
            item = dict(row, meshQuality=dict(age=age, interrupted=interrupted))
            return c.catalog.dashboard([], [item], "Mac")[0]
        self.assertTrue(read(0)["online"])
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

    async def test_borrowed_removed_and_corruption_repaired(self):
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
        self.assertFalse(c.vault.has(sha))
        self.assertFalse(c.catalog.records("attachment"))
        with self.assertRaises(Conflict):
            await c.content.read(sha)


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
