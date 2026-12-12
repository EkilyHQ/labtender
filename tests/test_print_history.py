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
