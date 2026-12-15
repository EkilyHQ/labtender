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

    async def test_preview_warmed_and_shared_after_restart(self):
        self.db.attach(1, "a", self.obj)
        self.db.warm_next()
        other = History(self.path)
        self.addCleanup(lambda: other.db and other.db.close())
        with patch.object(Archive, "paths", side_effect=AssertionError("unexpected miss")):
            expected = other.paths.read(other.archived(1))
            other.edit_queue("a", 0, add=dict(task="测试", plate=1, record=None, seconds=120),
                             upload=self.obj)
            self.assertEqual(expected, other.paths.read(other.queued_upload("a", 1)))
            self.job.history = other
            self.job.archive = self.obj
            await self.job.load(self.printer, self.job.token, True)
            self.assertEqual(self.job.path_data, expected)

    async def test_preview_concurrent_miss_corruption_and_invalidation(self):
        from contextlib import closing
        cache = self.db.paths
        with patch.object(self.obj, "paths", wraps=self.obj.paths) as build:
            results = await asyncio.gather(*(asyncio.to_thread(cache.read, self.obj) for _ in range(5)))
            self.assertEqual(len(set(results)), 1)
            build.assert_called_once()
            with closing(cache.connect()) as db, db:
                db.execute("UPDATE previews SET data=x'00'")
            cache.read(self.obj)
            from path_cache import VERSION
            with patch("path_cache.VERSION", VERSION + 1):
                cache.read(self.obj)
            with patch.dict(self.obj.info, plate=2):
                cache.read(self.obj)
            self.assertEqual(build.call_count, 4)

    def test_preview_budget_and_unavailable_storage(self):
        cache = self.db.paths
        with patch("path_cache.BUDGET", 4):
            cache.store("first", b"123")
            cache.store("second", b"456")
            self.assertIsNone(cache.lookup("first"))
            self.assertEqual(cache.lookup("second"), b"456")
        with patch.object(cache, "connect", side_effect=OSError()):
            self.assertTrue(cache.read(self.obj))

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

    def test_saved_previews_share_only_the_chosen_plates_public_settings(self):
        import io
        os.environ["LABTENDER_DEMO"] = "1"
        import app
        from slice_info import read_slices
        from test_slice_info import support_plate

        obj = Archive(io.BytesIO(support_plate()), "测试.gcode.3mf", 2)
        self.db.attach(1, "a", obj)
        self.db.record([self.event | dict(state="FINISH")])
        self.db.edit_queue("a", 0, add=dict(task="测试", plate=2, record=None), upload=obj)
        with patch.object(app, "history", self.db), TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as client, patch.object(app, "devices", return_value=[{"id": "a", "canReprint": True}]), \
                patch("print_history.read_slices", wraps=read_slices) as decode:
            upload = client.get("/api/v1/devices/a/queue/1").json()
            history = client.get("/api/v1/print-history/1/archive").json()
            self.assertEqual(upload["slice"], history["slice"])
            self.assertEqual(upload["slice"], self.db.files({})[0]["slices"][2])
            self.assertEqual(upload["slice"]["bed"], "纹理 PEI 打印板")
            self.assertEqual(upload["slice"]["nozzles"][0]["diameter"], 0.4)
            self.assertEqual(upload["slice"]["filaments"][0]["bedTemperature"], 55)
            self.assertNotIn("PRIVATE_", str(upload))
            self.assertNotIn("slice", obj.info)
            decode.assert_called_once()

    def test_preview_queued_upload_by_device_and_entry_without_dispatch(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app

        item = dict(task="测试", plate=1, record=None, seconds=120)
        queue = self.db.edit_queue("a", 0, add=item, upload=self.obj)
        with patch.object(app, "history", self.db), TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as client, patch.object(app, "devices", return_value=[
            {"id": "a", "canReprint": True}, {"id": "b", "canReprint": True}
        ]):
            url = "/api/v1/devices/a/queue/1"
            self.assertEqual(client.get(url).json()["filename"], "测试.gcode.3mf")
            self.assertEqual(client.get(url + "/cover").content, self.obj.cover)
            paths = client.get(url + "/paths")
            self.assertEqual(paths.status_code, 200)
            self.assertNotIn(b"SECRET", paths.content)
            for invalid in (url + "/download", url + "?part=download", url + "/top",
                            url + "/other", url.replace("/a/", "/b/"), url + "0",
                            url[:-1] + "0", url[:-1] + str(2**63)):
                self.assertEqual(client.get(invalid).status_code, 404)
            self.assertEqual(self.db.print_queues(["a"])["a"], queue)
            self.assertFalse(self.db.reprint_pending("a"))
            self.db.edit_queue("a", 1, entry=1)
            self.assertEqual(client.get(url).status_code, 404)

    async def test_restart_and_concurrent_preview_use_open_archive(self):
        from print_history import identifier
        self.printer.data["task_id"] = "run"
        self.db.db.execute("UPDATE prints SET identity=?", (identifier(self.printer.data),))
        self.db.attach(1, "a", self.obj)
        self.db.db.close()
        self.db = History(self.path)
        job = CurrentJob()
        job.observe(self.printer, self.printer.snapshot())
        with patch("jobs.fetch") as fetch:
            job.preserve(self.printer, self.db)
            results = await asyncio.gather(job.saving, job.load(self.printer, job.token),
                                           job.load(self.printer, job.token, True))
            self.assertIs(results[1], results[2])
            self.assertEqual(results[1].info, self.obj.info)
            self.assertTrue(job.path_data)
            fetch.assert_not_called()
        for data, plate, layers in [({}, 1, 10), ({"task_id":"new"}, 1, 10),
                                    (self.printer.data, 2, 10), (self.printer.data, 1, 11)]:
            self.assertIsNone(self.db.current_archive("a", data, "测试", plate, layers))

    async def test_no_uid_requires_digest_and_corruption_falls_back(self):
        name = "A1-" + self.obj.info["sha256"][:8]
        self.db.db.execute("UPDATE prints SET task=?,identity=NULL", (name,))
        self.db.attach(1, "a", Archive(self.raw, name + ".gcode.3mf", 1))
        self.assertEqual(self.db.current_archive("a", {}, name, 1, 10).cover, self.obj.cover)
        self.db.db.execute("UPDATE slice_files SET content=x'00'")
        self.event.update(task=name, identity=None)
        self.printer.data.update(subtask_name=name)
        self.job.observe(self.printer, self.printer.snapshot())
        with patch("jobs.fetch", return_value=self.obj) as fetch:
            self.job.preserve(self.printer, self.db)
            await self.job.saving
            await self.job.load(self.printer, self.job.token)
            fetch.assert_called_once()
        self.db.record([self.event | dict(state="FINISH"), self.event | dict(seen=4)])
        self.assertIsNone(self.db.current_archive("a", {}, name, 1, 10))
