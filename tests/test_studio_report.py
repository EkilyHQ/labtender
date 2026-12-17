"""Ledger, cache, signed cross-host projection and failure policy, with no real hardware."""
import io
import json
import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import Request
from fastapi.testclient import TestClient

from jobs import Archive
from print_history import History
import mesh
import shared_devices
import slice_stats
import studio_report as sr
import test_mesh as fixtures
from test_slice_stats import archive


def record(db, start, end, *, task="private name", device="a", plate=1, state="FINISH",
           identity="task-id", grams=100, seconds=500, errors=None):
    event = dict(device=device, printer="secret", task=task, identity=identity,
                 state="RUNNING", first=start, seen=start, progress=1, layer=2, layers=3, errors=[])
    if not plate:
        event.update(slice={"grams": grams, "seconds": seconds})
    db.record([event])
    if plate:
        db.attach(db.db.execute("SELECT max(id) FROM prints").fetchone()[0], device,
                  Archive(io.BytesIO(archive()), task + ".gcode.3mf", plate))
    if end:
        db.record([event | dict(state=state, first=end, seen=end, errors=errors or [])])


def hardware(device="a", serial="clear-serial-number"):
    return {device: shared_devices.fingerprint(dict(serial=serial))}


def totals(*groups):
    return sr.combine(list(groups), month=100, week=300)["all"]


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "sample.db"
        self.db = History(self.path)
        self.addCleanup(lambda: self.db.connection().close())

    def local(self):
        return sr.local(self.db, hardware())

    def test_count_runs_not_files_never_touch_queue_and_persist_per_plate(self):
        for start, plate in [(10, 1), (75, 1), (160, 2)]:
            record(self.db, start, start + 50, plate=plate)
        self.db.edit_queue("a", 0, add=dict(task="sample", record=1, plate=1))
        before = self.db.queue_details("a")
        with patch.object(slice_stats, "analyze", wraps=slice_stats.analyze) as count:
            first = totals(self.local())
            self.assertEqual(count.call_count, 0)
            self.assertEqual(first["grams"]["total"], 17)
            self.assertEqual(first["pending"], 3)
            self.assertIsNone(first["grams"]["flush"])
            self.assertEqual(len(self.db.stats_pending), 2)
            sr.warm_next(self.db)
            sr.warm_next(self.db)
            self.db.db.close()
            self.db = History(self.path)
            result = totals(self.local())
            self.assertEqual(count.call_count, 2)
            self.assertFalse(self.db.stats_pending)
            self.assertEqual(result["grams"]["covered"], 3)
            self.assertEqual(result["changes"], 2)
            self.assertEqual(result["palette"]["count"], 2)
            self.assertEqual(result["palette"]["top"], [
                {"grams": 11, "name": "#123456", "rgb": "123456"},
                {"grams": 6, "name": "松石绿", "rgb": "00B1B7"}])
            self.assertEqual(self.db.queue_details("a"), before)
            self.assertEqual(result["elapsed"], 150)
            self.assertEqual(result["seconds"]["total"], 220)
            self.assertEqual(result["finished"], 3)
            self.assertEqual(result["duplicates"], 0)
            with patch.object(slice_stats, "VERSION", slice_stats.VERSION + 1):
                self.assertEqual(totals(self.local())["pending"], 3)

    def test_time_only_for_cancelled_failed_no_live_photo_unknown_or_calibration(self):
        record(self.db, 1, 20, state="CANCELED")
        record(self.db, 30, 40, state="FAILED")
        record(self.db, 50, 60, task="auto_cali_for_user.gcode", plate=None)
        record(self.db, 70, 80, state="IDLE")
        record(self.db, 90, None)
        self.db.record([dict(device="photo", printer="Princiao", first=12, photoJobs=[
            dict(identity="a", task="pic", format="image/jpeg", state="FINISH",
                 first=12, ended=16, open=False)])])
        result = totals(self.local())
        self.assertEqual((result["finished"], result["cancelled"], result["failed"]), (0, 1, 1))
        self.assertEqual(result["elapsed"], 29)
        self.assertIsNone(result["longest"])
        self.assertIsNone(result["grams"]["total"])
        self.assertIsNone(result["seconds"]["total"])
        self.assertIsNone(result["changes"])
        self.assertFalse(self.db.stats_pending)

    def test_bad_ledger_entries_and_failed_archive_are_isolated(self):
        record(self.db, 10, 40)
        record(self.db, 80, 90, plate=None, grams=None, seconds=None)
        record(self.db, 92, 95, plate=None)
        self.db.db.execute("UPDATE prints SET slice='not-json' WHERE id=3")
        self.db.db.execute("UPDATE slice_files SET content=X'00'")
        self.db.db.commit()
        self.assertTrue(self.local().incomplete)
        sr.warm_next(self.db)
        result = totals(self.local())
        self.assertEqual(result["pending"], 0)
        self.assertEqual(result["finished"], 3)
        self.assertEqual(result["elapsed"], 43)
        self.assertEqual(result["grams"]["known"], 1)
        self.assertEqual(result["grams"]["unknown"], 5)
        self.assertIsNone(result["grams"]["flush"])
        self.assertEqual(result["palette"]["count"], 0)
        self.assertFalse(self.db.stats_pending)

    def test_bad_analysis_preserves_time_and_slice_totals(self):
        record(self.db, 10, 20)
        self.local()
        sr.warm_next(self.db)
        with self.db.db as db:
            db.execute("UPDATE plate_stats SET data='invalid'")
        source = self.local()
        self.assertTrue(source.incomplete)
        result = totals(source)
        self.assertEqual(result["finished"], 1)
        self.assertEqual(result["elapsed"], 10)
        self.assertEqual(result["grams"]["total"], 5)
        self.assertIsNone(result["grams"]["flush"])

    def test_dont_hold_ledger_lock_or_resurrect_a_deleted_archive(self):
        record(self.db, 10, 20)
        self.local()
        parse = slice_stats.analyze

        def purge(*args):
            self.assertTrue(self.db.lock.acquire(blocking=False))
            try:
                with self.db.db as db:
                    db.execute("DELETE FROM print_files")
                    db.execute("DELETE FROM slice_files")
            finally:
                self.db.lock.release()
            return parse(*args)

        with patch.object(slice_stats, "analyze", side_effect=purge) as analyze:
            sr.warm_next(self.db)
            analyze.assert_called_once()
        self.assertEqual(self.db.db.execute("SELECT count(*) FROM plate_stats").fetchone()[0], 0)
        self.assertFalse(self.db.db.execute("SELECT 1 FROM slice_files").fetchone())
        result = totals(self.local())
        self.assertEqual(result["grams"]["total"], 5)
        self.assertIsNone(result["grams"]["tower"])

    def test_crossing_month_day_boundaries_and_parallel_work_conserve_time(self):
        for device, start, end in [("a", 10, 100), ("b", 20, 90), ("c", 30, 70), ("a", 101, 300)]:
            record(self.db, start, end, device=device, plate=None)
        periods = sr.combine([self.local()], month=100, week=300)
        all_time, month, week = (periods[k] for k in ("all", "month", "week"))
        self.assertEqual(all_time["elapsed"], 399)
        self.assertEqual(all_time["parallel"], 70)
        self.assertEqual(all_time["occupied"], 289)
        self.assertEqual(all_time["longest"], 199)
        self.assertEqual(month["elapsed"], 289)
        self.assertEqual(week["elapsed"], 199)
        self.assertEqual(week["grams"]["total"], 100)
        self.assertEqual(week["parallel"], 0)

    def test_missing_identity_fallback_and_conflicting_independent_feeds(self):
        record(self.db, 1, 70, identity=None)
        record(self.db, 70, 120, identity=None)
        a = self.local()
        b = sr.Source(rows=[r.model_copy(update={"first": r.first + 10}) for r in a.rows], incomplete=False)
        self.assertEqual(totals(a, b)["duplicates"], 2)
        self.assertEqual(totals(a, b)["elapsed"], 119)
        # Same ID, name, file and time on another physical printer.
        other = sr.local(self.db, hardware(serial="physically-different"))
        self.assertEqual(totals(a, other)["finished"], 4)
        self.assertEqual(totals(a, sr.local(self.db, {}))["finished"], 4)
        self.assertEqual(totals(a, sr.local(self.db, {}))["unverified"], 2)

    def test_legacy_data_zero_motion_and_missing_are_distinct(self):
        record(self.db, 1, 70, plate=2)
        record(self.db, 72, 100, plate=None, grams=3, seconds=None)
        self.local()
        sr.warm_next(self.db)
        r = totals(self.local())
        self.assertEqual(r["grams"], dict(total=10, known=2, covered=1, flush=0, tower=0, other=7, unknown=3))
        self.assertEqual(r["seconds"]["known"], 1)
        self.assertEqual(r["seconds"]["covered"], 1)
        self.assertEqual(r["changes"], 0)
        self.assertEqual(r["changeCoverage"], 1)
        self.assertEqual(r["seconds"]["total"], 120)

    def test_full_history_is_not_limited_to_timeline(self):
        items = [(f"job-{i}", i * 10, i * 10 + 4) for i in range(1, 552)]
        with self.db.connection() as db:
            db.executemany("""INSERT INTO prints(task,first,ended,device,printer,seen,state,open)
                           VALUES(?,?,?,'a','test',1,'FINISH',0)""", items)
        self.assertEqual(totals(self.local())["finished"], 551)

    def test_no_phantom_unknown_bucket_for_fractional_weights(self):
        record(self.db, 30, 90, plate=None, grams=0.1)
        row = self.local().rows[0]
        row.detail = sr.Breakdown(flush=sr.Part(grams=0.01), tower=sr.Part(grams=0.02))
        rows = [row] * 10
        self.assertEqual(sr._metric(rows, "grams")["unknown"], 0)
        rows.append(row.model_copy(update={"grams": 0.005, "detail": None}))
        self.assertEqual(sr._metric(rows, "grams")["unknown"], 0.005)

    def test_inconsistent_estimates_dont_overfill_bars(self):
        record(self.db, 1, 60, plate=None, grams=10)
        r = self.local()
        r.rows[0].detail = sr.Breakdown(flush=sr.Part(grams=9), tower=sr.Part(grams=2))
        data = totals(r)
        self.assertEqual(data["grams"]["unknown"], 10)
        self.assertIsNone(data["grams"]["other"])

    def test_projected_dashboard_endpoint_no_source_without_signed_tunnel(self):
        with patch.dict(os.environ, LABTENDER_DEMO="1"):
            import app
        record(self.db, 10, 20)
        with patch.object(app, "history", self.db), patch.object(app, "healthy", return_value=True), \
                patch.object(app, "can_manage", return_value=False), \
                patch.object(app.room, "file_request", side_effect=AssertionError()) as remote:
            client = TestClient(app.app, base_url="http://localhost", client=("127.0.0.1", 8888))
            self.addCleanup(client.close)
            response = client.get("/api/v1/studio-report?month=50&week=100")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["periods"]["all"]["grams"]["total"], 5)
            self.assertNotIn("identity", response.text)
            self.assertNotIn("private", response.text)
            self.assertEqual(client.get(mesh.REPORT).status_code, 403)
            self.assertEqual(client.get("/api/v1/studio-report?month=-1&week=1").status_code, 422)
            remote.assert_not_called()


class SharedReports(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.MeshTests.asyncSetUp(self)
        await fixtures.MeshTests.pair(self)
        self.one, self.two = History(":memory:"), History(":memory:")
        self.addCleanup(lambda: self.one.connection().close())
        self.addCleanup(lambda: self.two.connection().close())
        record(self.one, 10, 60)
        record(self.two, 11, 59, device="some-alias")
        record(self.two, 80, 180, device="some-alias")
        record(self.two, 100, 220, device="a")
        self.keys = hardware("some-alias") | hardware("a", serial="another-physical-printer")

    async def test_one_hop_merge_enrich_repeat_and_distinct_alias(self):
        @self.b.dashboard.get(mesh.REPORT)
        async def source(req: Request):
            self.assertTrue(req.scope[mesh.TUNNEL]())
            self.assertIn(mesh.CALLER, req.scope)
            return sr.local(self.two, self.keys)

        sr.local(self.two, self.keys)
        sr.warm_next(self.two)
        raw = await self.left.file_request(fixtures.B.id, mesh.REPORT, 65536)
        for secret in ("private name", "task-id", "clear-serial-number", "some-alias", "secret", "filename"):
            self.assertNotIn(secret, raw.decode())
        data = await sr.report(self.one, hardware(), self.left, 100, 200)
        self.assertEqual(data["hosts"], 2)
        result = data["periods"]["all"]
        self.assertEqual((result["finished"], result["duplicates"]), (3, 1))
        self.assertEqual(result["grams"]["total"], 15)
        self.assertEqual(result["grams"]["covered"], 3)
        self.assertEqual(result["elapsed"], 270)
        self.assertEqual(result["parallel"], 80)
        self.assertEqual(result["pending"], 0)
        self.assertNotIn("physical", json.dumps(data))
        async with self.a.browser() as ui:
            self.assertEqual((await ui.get(self.b.base + mesh.REPORT)).status_code, 404)
        self.assertFalse(mesh.permitted("POST", mesh.REPORT))

    async def test_missing_old_and_malformed_peers(self):
        local = await sr.report(self.one, hardware(), self.left, 100, 200)
        self.assertEqual(local["unavailable"], 1)
        self.assertEqual(local["periods"]["all"]["finished"], 1)
        for bad in [b"{}", b'{"rows":[{"seconds":-1}],"incomplete":false}', b"not json"]:
            with patch.object(self.left, "file_request", return_value=bad):
                result = await sr.report(self.one, hardware(), self.left, 100, 200)
                self.assertEqual(result["unavailable"], 1)
        with patch.object(self.left, "connected", return_value=False):
            result = await sr.report(self.one, hardware(), self.left, 100, 200)
            self.assertEqual(result["offline"], 1)
            self.assertEqual(result["periods"]["all"]["finished"], 1)

    async def test_local_read_failure_explicit(self):
        with patch.object(self.one, "connection", side_effect=sqlite3.OperationalError):
            data = await sr.report(self.one, {}, None, 1, 2)
            self.assertTrue(data["incomplete"])
            self.assertEqual((data["hosts"], data["unavailable"]), (0, 1))
            self.assertIsNone(data["periods"]["all"]["elapsed"])

class InsightsTest(unittest.TestCase):
    def test_priced_rolls_history_conflicts_and_intervals(self):
        a,b = "1"*24, "2"*24
        prices = {a:100,b:200}
        def run(start, end, tag, device="a"):
            return sr.Run(first=start, ended=end, title="d"*64, plate="e"*64,
                connection=device*64, physical=device*64, state="FINISH", grams=10, seconds=80,
                rolls=[("PLA","00B1B7",tag)],
                detail=sr.Breakdown(flush=sr.Part(grams=1,seconds=5),tower=sr.Part(grams=1,seconds=2),
                    support=2,model=6, materials=[sr.Material(kind="PLA",rgb="00B1B7",grams=8,meters=3),
                    sr.Material(kind="TPU",rgb="FF0000",grams=2,meters=1)],
                    colors=[sr.Color(rgb="00B1B7",grams=8),sr.Color(rgb="FF0000",grams=2)]))
        rows=[run(86350,86450,a),run(86450,86550,b),run(86400,86500,"","b")]
        def calc(rows):
            return sr.combine([sr.Source(rows=rows,incomplete=False)],86400,1,prices,0,86600)
        x=calc(rows)["all"]["extra"]
        self.assertAlmostEqual(x["cost"],2.4)
        self.assertEqual((x["priced"],x["meters"],x["repeat"],x["colors"]),(16,12,3,2))
        self.assertEqual(x["materials"],{"PLA":24,"TPU":6})
        self.assertEqual(x["components"]["model"],18)
        self.assertEqual(x["tax"]["seconds"]["value"],21)
        self.assertEqual((x["average"],x["actual"],x["expected"]),(100,300,240))
        self.assertEqual((x["simultaneous"],x["parallel"],x["streak"]),(100,100,2))
        self.assertEqual((x["ranks"][0]["night"],x["ranks"][0]["longest"]),(150,200))
        self.assertEqual(sum(calc(rows)["month"]["extra"]["days"].values()),250)
        rows[0].rolls.append(("PLA","00B1B7",b))
        self.assertIsNone(calc(rows[:1])["all"]["extra"]["cost"])
        rows[1].rolls=[]
        self.assertIsNone(calc(rows)["all"]["extra"]["cost"])

    def test_telemetry_roll_scoped_to_run(self):
        from materials import Reports
        from print_history import Events
        report=Reports()
        item=dict(type="PLA",active=True,status="loaded",color="112233FF",label="AMS 1",remaining=50)
        patch={"ams":{"ams":[{"tray":[{"tray_uuid":"12345678"}]}]}}
        report.update("a",patch,patch,[item],100)
        rolls=report.active_rolls([item])
        self.assertTrue(next(iter(rolls))[2])
        events=Events()
        data=dict(state="RUNNING",task="sample",progress=1,layer=2,layers=10,errors=[])
        events.put({"id":"a"},data,{},100,rolls)
        events.put({"id":"a"},data,{},101)
        events.put({"id":"a"},data|dict(state="FINISH"),{},120)
        db=History(":memory:")
        self.addCleanup(lambda:db.connection().close())
        db.record(events.drain())
        self.assertEqual(set(sr.local(db,{}).rows[0].rolls),rolls)
