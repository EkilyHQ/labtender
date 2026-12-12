import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from jobs import Archive, CurrentJob
from print_history import History
from test_jobs import sample


class ArchiveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "prints.db"
        self.db = History(self.path)
        self.addCleanup(lambda: self.db.db and self.db.db.close())
        self.event = dict(device="a", printer="A", task="测试", first=1, seen=1,
                          state="RUNNING", progress=5, layer=1, layers=10,
                          errors=[], identity="first")
        self.db.record([self.event])
        self.job = CurrentJob()
        self.printer = SimpleNamespace(
            info={"id": "a"}, data={"subtask_name": "测试"}, model="A1",
            lock=Lock(), job_generation=1,
            snapshot=lambda: dict(self.event, online=True))
        self.job.observe(self.printer, self.printer.snapshot())
        self.raw = sample()
        self.obj = Archive(self.raw, "测试.gcode.3mf", 1)

    async def test_background_without_viewer_and_reprint(self):
        with patch("jobs.fetch", return_value=self.obj) as fetch:
            self.job.preserve(self.printer, self.db)
            await self.job.saving
            self.job.preserve(self.printer, self.db)
            fetch.assert_called_once()
        self.db.record([self.event | dict(state="FINISH", seen=2, first=2),
                        self.event | dict(identity="second", seen=3, first=3)])
        self.db.db.close()
        self.db = History(self.path)
        new, old = self.db.page({"a"})["items"]
        self.assertFalse(new["archived"])
        self.assertTrue(old["archived"])
        self.assertEqual(self.db.archived(old["id"]).buf.getvalue(), self.raw.getvalue())
        self.db.attach(new["id"], "a", self.obj)
        self.assertEqual(self.db.db.execute("SELECT count(*) FROM slice_files").fetchone()[0], 1)

    async def test_stale_transfer_never_attaches_to_reprint(self):
        def fetch(*_):
            self.printer.job_generation += 1
            self.db.record([self.event | dict(identity="second")])
            return self.obj

        with patch("jobs.fetch", side_effect=fetch):
            self.job.preserve(self.printer, self.db)
            await self.job.saving
        self.assertFalse(any(r["archived"] for r in self.db.page({"a"})["items"]))

    def test_bound_archive_and_integrity(self):
        with self.assertRaises(ValueError):
            self.db.attach(1, "wrong", self.obj)
        with self.assertRaises(ValueError):
            self.db.attach(1, "a", Archive(sample(), "other.3mf", 1))
        self.db.attach(1, "a", self.obj)
        self.db.db.execute("UPDATE slice_files SET content=content||x'00'")
        self.db.db.execute("UPDATE slice_files SET content=CAST(content AS BLOB)")
        with self.assertRaises(ValueError):
            self.db.archived(1)

    def test_archive_routes_after_finish(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app

        self.db.attach(1, "a", self.obj)
        self.db.record([self.event | dict(state="FINISH")])
        with patch.object(app, "history", self.db), TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as client:
            url = "/api/v1/print-history/1/archive"
            self.assertEqual(client.get(url).json()["plate"], 1)
            self.assertEqual(client.get(url + "/cover").content, self.obj.cover)
            self.assertEqual(client.get(url + "/top").status_code, 404)
            self.assertNotIn(b"SECRET", client.get(url + "/paths").content)
            response = client.get(url + "/download")
            self.assertEqual(response.content, self.raw.getvalue())
            self.assertIn("attachment", response.headers["content-disposition"])
            self.assertEqual(client.get(url + "/other").status_code, 404)
            self.assertEqual(client.get(url.replace("/1/", "/2/")).status_code, 404)
