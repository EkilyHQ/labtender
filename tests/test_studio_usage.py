"""One debit, stable raw observations and revision-bound manual assignment."""
import json
from types import SimpleNamespace

import supply_records
import studio_report
from test_feed_tracker import untagged, A, B
from test_studio_devices import StudioLab
from test_studio_catalog import goods
import test_membership as membership


class Usage(StudioLab):
    async def test_correction_survives_loss_and_new_observer(self):
        a, b, c = await self.devices()
        untagged(a.history)
        a.catalog.inventory = SimpleNamespace(response=goods)
        await a.catalog.tick()
        device = "studio_" + self.key[:32]
        number, = [row["id"] for row in b.catalog.page(self.key)["items"] if row["state"] == "FINISH"]
        self.assertEqual(len(b.catalog.records("usage")), 1)
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        path = f"/manage/history-links/{number}/feeds?device={device}"
        async with self.hosts["b"].browser() as client:
            registered = await client.post("/manage/roll-weights",
                                           json=dict(label="fixture", id="", grams=750, revision=""))
            self.assertEqual(registered.status_code, 200, registered.text)
            tag = registered.json()["id"]
            await self.poll("bc")
            b.config["materialPrices"] = {tag: 100}
            read = await client.get(path)
            self.assertEqual(read.status_code, 200, read.text)
            original = read.json()
            self.assertEqual(original["events"][0]["feed"]["tag"], "")
            note = dict(revision=original["revision"], seq=1, tag=tag, confirm=True)
            self.assertEqual((await client.post(path, json=dict(note, confirm=False))).status_code, 422)
            written = await client.post(path, json=note)
            self.assertEqual(written.status_code, 200, written.text)
            self.assertEqual((await client.post(path, json=note)).status_code, 409)
            latest = (await client.get(path)).json()
            self.assertEqual(latest["parts"][0]["feed"]["tag"], tag)
            self.assertEqual(latest["parts"][0]["cost"], 1)
            self.assertTrue(latest["events"][0]["manual"])
            self.assertEqual(written.json()["revision"], latest["revision"])
            self.assertEqual((await client.get(f"/manage/history-links/{number}/feeds?device=other")).status_code, 404)

        def verify(node):
            source = node.catalog.reports()
            stock = supply_records.usage([source], {tag: dict(grams=750)})["rolls"][tag]
            self.assertEqual((stock["remaining"], stock["count"]), (740, 1))
            self.assertEqual(studio_report.combine([source], 0, 0, {tag: 100})["all"]["extra"]["cost"], 1)
        verify(c)
        # A second installation reports the same run without seeing the edit.
        for k in "abc":
            self.wire(k, "abc")
        await self.poll("abc")
        await self.converge("abc")
        self.assertNotIn(tag, a.history.connection().execute("SELECT payload FROM supply_events").fetchone()[0])
        untagged(b.history)
        b.history.connection().execute("UPDATE prints SET device=? WHERE id=2", (device,))
        b.history.connection().commit()
        b.catalog.retry_at = 0
        await b.catalog.tick()
        self.assertEqual(len(c.catalog.records("usage")), 2)
        verify(a)
        c.disconnect()
        c = membership.reboot(self, "c").center
        verify(c)
        self.assertEqual(len(c.catalog.records("assignment")), 1)
        self.assertEqual(c.catalog.event(number)["id"], b.catalog.event(number)["id"])
        await self.poll("abc")
        await self.converge("abc", 2)
        async with self.hosts["b"].browser() as client:
            current = (await client.get(path)).json()
            undo = dict(note, tag="", revision=current["revision"])
            self.assertEqual((await client.post(path, json=undo)).status_code, 200)
            self.assertEqual((await client.post(path, json=undo)).status_code, 409)
            self.assertFalse((await client.get(path)).json()["events"][0]["manual"])
        self.assertEqual(len(a.catalog.records("assignment")), 2)
        self.assertEqual(supply_records.usage([a.catalog.reports()], {tag: dict(grams=750)})["rolls"][tag]["count"], 0)

    async def test_two_rfid_observations_of_one_run_are_not_summed(self):
        a, b, c = await self.devices()
        for n, tag in ((a, A), (b, B)):
            untagged(n.history)
            with n.history.connection() as db:
                payload = json.loads(db.execute("SELECT payload FROM supply_events").fetchone()[0])
                db.execute("UPDATE supply_events SET payload=?", (json.dumps(dict(payload, tag=tag)),))
                db.execute("UPDATE prints SET device=? WHERE id=2", (n.printers[0].info["id"],))
            await n.catalog.tick()
        report = c.catalog.reports()
        finished, = [r for r in report.rows if r.state == "FINISH"]
        self.assertTrue(finished.supply.partial)
        self.assertTrue(report.incomplete)
        self.assertEqual(len(c.catalog.records("usage")), 2)
        stock = supply_records.usage([report], {key: dict(grams=500) for key in (A, B)})
        self.assertEqual([v["remaining"] for v in stock["rolls"].values()], [500,500])
