from contextlib import closing
import plistlib
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from photo import Photo, photo_job, query_jobs
from print_history import History, collect


def sample(number, state, name="sample.jpg"):
    return {
        "job-uuid": f"urn:uuid:sample-{number}",
        "job-id": number, "job-state": state,
        "job-name": name, "document-format": "image/jpeg",
        "job-printer-up-time": 3600,
        "time-at-creation": 3000 + number, "time-at-completed": 3500,
    }


class PhotoHistoryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "history.db"
        self.history = History(self.path)
        self.addCleanup(lambda: self.history.db and self.history.db.close())

    def observe(self, *jobs):
        batch = [photo_job(job, 5000) for job in jobs]
        self.history.record([dict(device="test", printer="Photo", first=5000, photoJobs=batch)])
        self.assertFalse(self.history.error)
        return self.history.page({"test"}, device="test")["items"]

    def test_queue_reprint_and_restart(self):
        rows = self.observe(sample(1, 5), sample(2, 3))
        self.assertEqual([x["state"] for x in rows], ["QUEUED", "RUNNING"])
        self.assertTrue(all(x["open"] for x in rows))
        self.history.db.close()
        self.history = History(self.path)
        rows = self.observe(sample(1, 9), sample(2, 5))
        self.assertEqual([x["state"] for x in rows], ["RUNNING", "FINISH"])
        self.assertEqual(rows[1]["ended"], 4900)
        self.assertEqual(rows[1]["first"], 4401)
        self.assertEqual(rows[1]["format"], "image/jpeg")
        self.assertNotIn("identity", rows[1])
        self.assertEqual(self.observe()[0]["state"], "UNKNOWN")
        rows = self.observe(sample(2, 7), sample(3, 8))
        self.assertEqual([x["state"] for x in rows], ["FAILED", "CANCELLED", "FINISH"])
        self.assertEqual(self.observe(sample(3, 8)), rows)

    def test_upgrade_preserves_3d(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
            CREATE TABLE prints (id INTEGER PRIMARY KEY,device TEXT,printer TEXT,
                task TEXT,identity TEXT,state TEXT,first REAL,seen REAL,ended REAL,
                progress REAL,layer INTEGER,layers INTEGER,errors TEXT,slice TEXT,open INTEGER);
            CREATE UNIQUE INDEX current_print ON prints(device) WHERE open=1;
            INSERT INTO prints(device,printer,task,state,first,seen,errors,open)
              VALUES ('3d','Demo','part','RUNNING',1,2,'[]',1);
            """)
        self.observe(sample(1, 4), sample(2, 6))
        row, = self.history.page({"3d"}, device="3d")["items"]
        self.assertTrue(row["open"])
        self.assertEqual(row["task"], "part")
        self.assertNotIn("format", row)

    @patch("photo.subprocess.run")
    def test_ipp_groups_and_race(self, run):
        def report(*batches):
            run.return_value.stdout = plistlib.dumps(dict(
                Successful=True, Tests=[dict(ResponseAttributes=[{}, *rows]) for rows in batches]
            )) + b"\\nSummary: 2 tests"
        report([sample(1, 5)], [sample(1, 9), sample(2, 9)])
        jobs = query_jobs("192.0.2.1")
        self.assertEqual([x["state"] for x in jobs], ["FINISH", "FINISH"])
        self.assertEqual(run.call_args.kwargs["input"].count(b"OPERATION Get-Jobs"), 2)
        report([])
        with self.assertRaises(ValueError):
            query_jobs("192.0.2.1")

    @patch("photo.query_jobs", side_effect=ValueError())
    @patch("photo.subprocess.run")
    def test_failed_query_does_not_clear_history_or_status(self, run, query):
        p = Photo(dict(id="test", name="Demo", host="192.0.2.1"))
        run.return_value.stdout = (
            "printer-device-id (text) = MFG:Princiao;MDL:Smart 2 Pro;\n"
            "printer-state (enum) = idle\n"
        )
        with patch.object(p.ending, "wait", side_effect=lambda _: p.ending.set()):
            p.poll()
        self.assertTrue(p.snapshot()["jobsError"])
        self.assertTrue(p.snapshot()["online"])
        self.assertEqual(collect([p]), [])
