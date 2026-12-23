from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from print_history import Events, History


class PrintHistoryTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "history.db"
        self.history = History(self.path)
        self.events = Events()
        self.addCleanup(lambda: self.history.db and self.history.db.close())

    def emit(self, state, t, device="a", task="sample", uid=0):
        self.events.put(
            dict(id=device, name="Printer"),
            dict(state=state, task=task, progress=t, layer=t, layers=100, errors=[]),
            dict(task_id=uid),
            t,
        )

    def rows(self, online=("a",), **opts):
        self.history.record(self.events.drain())
        return self.history.page(online, **opts)["items"]

    def test_terminal_for_a_different_run_cannot_close_a_same_name_job(self):
        self.emit("RUNNING", 1, uid=1)
        self.emit("CANCELLED", 2, uid=2)
        prior, = self.rows()
        self.assertEqual(prior["state"], "UNKNOWN")
        self.emit("RUNNING", 3, uid=3)
        self.emit("FINISH", 4)  # Firmware may clear the identifier on completion.
        self.assertEqual([r["state"] for r in self.rows()], ["FINISH", "UNKNOWN"])

    def test_dismissal_must_match_the_record_identity_as_well_as_the_terminal_time(self):
        from diagnostics import FAILED
        self.emit("RUNNING", 1, uid=1)
        self.emit("FAILED", 2, uid=1)
        start, failure = self.events.drain()
        self.history.record([start, dict(failure, errors=[FAILED])])
        self.emit("CANCELLED", 3, uid=2)
        notice, = self.events.drain()
        self.history.record([dict(notice, corrects=2)])
        self.assertEqual(self.rows()[0]["state"], "FAILED")
        self.history.record([dict(notice, identity=failure["identity"], task="other", corrects=2)])
        self.assertEqual(self.rows()[0]["state"], "FAILED")

    def test_restart_offline_and_reprint(self):
        self.emit("RUNNING", 1)
        self.emit("RUNNING", 2)
        e = self.events.drain()[0]
        self.history.record([e | dict(slice={"grams": 20})])
        self.history.db.close()
        self.history = History(self.path)
        self.assertEqual(self.rows(())[0]["state"], "OFFLINE")
        self.emit("RUNNING", 3)
        self.emit("PAUSE", 4)
        self.emit("RUNNING", 5)
        self.emit("FINISH", 6)
        self.rows()
        self.emit("FINISH", 7)
        self.emit("RUNNING", 8)
        self.emit("FAILED", 9)
        last, first = self.rows()
        self.assertEqual(
            (first["first"], first["ended"], first["slice"]["grams"]), (1, 6, 20)
        )
        self.assertEqual((last["state"], last["ended"]), ("FAILED", 9))
        self.assertIsNone(last["slice"])

    def test_recycled_job_id_is_not_unique_evidence_after_restart(self):
        self.emit("RUNNING", 1, uid=5)
        self.emit("FINISH", 2, uid=5)
        self.emit("RUNNING", 3, uid=5)
        self.emit("CANCELLED", 4, uid=5)
        self.assertEqual([r["state"] for r in self.rows()], ["CANCELLED", "FINISH"])
        self.assertIsNone(self.history.last_cancellation("a"))

    def test_uncertain_results_and_cursor(self):
        self.emit("FINISH", 1)
        self.emit("RUNNING", 2, uid=10)
        self.emit("RUNNING", 3, uid=11)
        self.emit("IDLE", 4)
        self.emit("RUNNING", 5, "b")
        self.emit("RUNNING", 6)
        latest, prev = self.rows(device="a", limit=2)
        self.assertTrue(latest["open"])
        self.assertEqual(prev["state"], "UNKNOWN")
        self.assertIsNone(prev["ended"])
        (older,) = self.rows(device="a", before=prev["id"])
        self.assertNotIn("identity", older)
        self.assertEqual(older["first"], 2)
        self.assertEqual(len(self.rows(device="b")), 1)

    def test_switch_and_cancel(self):
        self.emit("PREPARE", 1)
        self.emit("RUNNING", 2, task="next")
        self.emit("CANCELLED", 3, task="next")
        self.assertEqual([r["state"] for r in self.rows()], ["CANCELLED", "UNKNOWN"])

    def test_timeline_scope_overlap_and_open_runs(self):
        self.emit("RUNNING", 1, device="gone")
        self.emit("RUNNING", 1, task="old")
        self.emit("FINISH", 3, task="old")
        self.emit("RUNNING", 4, task="auto_cali_for_user_param.gcode")
        self.emit("FINISH", 9, task="auto_cali_for_user_param.gcode")
        self.emit("RUNNING", 10, task="current")
        self.emit("RUNNING", 1, device="b", task="long")
        self.history.record(self.events.drain())
        result = self.history.timeline(["a","b"], 8)
        self.assertFalse(result["more"])
        self.assertEqual([r["task"] for r in result["items"]],
                         ["current", "long", "auto_cali_for_user_param.gcode"])
        self.assertTrue(result["items"][-1]["calibration"])
        self.assertTrue(result["items"][0]["open"])
        self.assertEqual(result["items"][-1]["ended"], 9)
        self.assertFalse({"errors", "identity", "slice", "format"} & result["items"][0].keys())
        self.assertEqual(self.history.timeline([], 1)["items"], [])
        self.assertTrue(self.history.timeline(["a","b"], 8, limit=2)["more"])

    def test_timeline_keeps_photo_completion_times_and_omits_queue(self):
        self.history.record([dict(device="photo", printer="Photo", first=1000, photoJobs=[
            dict(identity=str(i), task=state, state=state, format="image/jpeg",
                 first=t, ended=t+5 if state == "FINISH" else None, open=state != "FINISH")
            for i,(state,t) in enumerate([("FINISH",5),("FINISH",18),("QUEUED",19),
                                          ("HELD",19),("RUNNING",20)])
        ])])
        rows = self.history.timeline(["photo"],20)["items"]
        self.assertEqual([(x["state"], x["first"], x["ended"]) for x in rows],
                         [("RUNNING",20,None),("FINISH",18,23)])

    def test_timeline_uses_history_cancel_interpretation(self):
        self.emit("RUNNING", 10)
        self.emit("FAILED", 12)
        self.history.record(self.events.drain())
        self.history.db.execute("UPDATE prints SET errors=?", ('["打印错误 0x0300400C"]',))
        self.assertEqual(self.history.timeline(["a"], 10)["items"][0]["state"], "CANCELLED")
