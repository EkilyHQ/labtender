"""Read-only file library and the in-process MCP upload handoff. No devices."""
import asyncio
import hashlib
import io
import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import jobs
import new_jobs
from admin import management
from agent_mcp.api import Dashboard
from print_history import History
from test_new_jobs import sliced
from test_reprint import fake_printer


class FilesTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.history = History(Path(tmp) / "history.sqlite3")
        self.history.connection()
        self.addCleanup(lambda: self.history.db.close())
        self.printer = fake_printer()
        self.raw = sliced()
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.event = dict(device="test", printer="Test", task="Same", first=1, seen=1,
                          state="RUNNING", progress=5, layer=1, layers=10,
                          errors=[], identity="private")
        self.names = {"test": "Test"}

    def attach(self, name, data, plate, stamp):
        event = self.event | dict(task=name, first=stamp, seen=stamp, identity=str(stamp))
        self.history.record([event, event | dict(state="FINISH", seen=stamp + 1)])
        record = self.history.page({"test"})["items"][0]["id"]
        obj = jobs.Archive(io.BytesIO(data), jobs.filename(name), plate)
        self.history.attach(record, "test", obj)
        return record

    def test_deduplicate_content_only_and_preserve_exact_links(self):
        self.attach("Same", self.raw, 1, 1)
        self.attach("New name", self.raw, 2, 5)
        other = sliced(header="; revised")
        self.attach("Same", other, 2, 10)
        self.history.edit_queue("test", 0, add=dict(task="Same", record=1, plate=1))
        self.history.edit_queue("test", 1, add=dict(task="Same", record=1, plate=1))
        self.history.record([self.event | dict(task="No file", first=30, seen=30)])
        with patch("jobs.Archive.__init__", side_effect=AssertionError("index decoded a ZIP")):
            revised, first = self.history.files(self.names)
        self.assertEqual(revised["sha256"], hashlib.sha256(other).hexdigest())
        self.assertEqual(first["sha256"], self.sha)
        self.assertEqual(first["size"], len(self.raw))
        self.assertEqual([u["plate"] for u in first["uses"]], [2, 1, 1, 1])
        self.assertEqual([u["record"] for u in first["uses"]], [2, 1, 1, 1])
        self.assertEqual([u.get("entry") for u in first["uses"]], [None, None, 1, 2])
        self.assertNotIn("source", first["uses"][0])
        self.assertNotIn("identity", json.dumps(first))

    def test_mcp_source_and_original_name_survive_queue_restart_and_archive(self):
        admin = management({"devices": []}, [self.printer], None, 8081,
                           demo=False, history=self.history)
        req = SimpleNamespace(headers={"host": "127.0.0.1:8081"},
                              scope={"server": ("127.0.0.1", 8081)}, client=("127.0.0.1", 9999))
        api = Dashboard(None, admin, req)

        async def enqueue():
            resp = await api.upload("test", "MCP 测试.3mf", self.raw)
            staged = admin.state.job_uploads.staged_files()
            self.assertEqual(staged[0]["source"], "mcp")
            self.assertEqual(staged[0]["sha256"], self.sha)
            self.assertNotIn(resp["upload"], json.dumps(staged))
            await api.post("reprint/queue", device="test", revision=0,
                           upload=resp["upload"], plate=2)
            self.assertFalse(admin.state.job_uploads.staged_files())

        asyncio.run(enqueue())
        restored = History(self.history.path)
        self.addCleanup(lambda: restored.db.close())
        use = restored.files(self.names)[0]["uses"][0]
        self.assertEqual((use["source"], use["kind"], use["original"]),
                         ("mcp", "queue", "MCP 测试.3mf"))
        obj = restored.queued_upload("test", 1)
        restored.resolve_reprint("test", 1, "accepted")
        self.assertEqual(restored.files(self.names), [])
        self.assertEqual(restored.db.execute("SELECT count(*) FROM queued_file_info").fetchone()[0], 0)
        restored.record([self.event | dict(task=obj.info["filename"])])
        restored.attach(1, "test", obj)
        saved = self.history.files(self.names)[0]["uses"][0]
        self.assertEqual((saved["kind"], saved["source"], saved["original"]),
                         ("archive", "mcp", "MCP 测试.3mf"))
        self.printer.client.publish.assert_not_called()

    def test_staging_is_manager_only_and_never_lists_photos_or_tickets(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app
        admin = management({"devices": []}, [self.printer], None, 8081,
                           demo=False, history=self.history)
        store = admin.state.job_uploads
        with TestClient(admin, base_url="http://127.0.0.1:8081", client=("127.0.0.1", 9001)) as api:
            res = api.post("/manage/jobs/upload?device=test", content=self.raw, headers={
                "origin":"http://127.0.0.1:8081", "x-labtender":"manage",
                "content-type":"application/octet-stream", "x-labtender-filename":"web.3mf",
                "x-labtender-mcp":"true"})
            key = res.json()["upload"]
            photo = new_jobs.Document(self.printer, b"secret-pixels", "private.jpeg", media="paper")
            store.items["photo-key"] = photo, time.monotonic() + 300
            with (patch.object(app, "history", self.history),
                  patch.object(app.app.state, "management", admin, create=True),
                  TestClient(app.app, base_url="http://localhost", client=("127.0.0.1", 8888)) as client):
                with patch.object(app, "can_manage", return_value=False):
                    self.assertEqual(client.get("/api/v1/files").json()["items"], [])
                with patch.object(app, "can_manage", return_value=True):
                    data = client.get("/api/v1/files")
                    self.assertEqual(data.headers["cache-control"], "no-store")
                    for secret in (key, "private.jpeg", "photo-key", "secret-pixels", "access_code"):
                        self.assertNotIn(secret, data.text)
                    doc = data.json()["items"][0]["uses"][0]
                    self.assertEqual((doc["kind"], doc["source"]), ("staged","web"))
                    store.items[key] = store.items[key][0], time.monotonic() - 1
                    self.assertEqual(client.get("/api/v1/files").json()["items"], [])
                    self.assertEqual(client.get("/api/v1/files/" + self.sha + "/download").status_code,404)

    def test_organization_is_local_to_managers_and_never_exposes_photos(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app
        admin = management({"devices": []}, [self.printer], None, 8081, history=self.history)
        url = "/manage/files/folders"
        headers = {"origin": "http://127.0.0.1:8081", "x-labtender": "manage"}
        with TestClient(admin, base_url=headers["origin"], client=("127.0.0.1", 9001)) as api:
            create = dict(revision=0, action="create", parent=0, name="私人项目")
            self.assertEqual(api.post(url, json=create).status_code, 403)
            self.assertEqual(api.post(url, json=create, headers=headers).status_code, 200)
            private = new_jobs.Document(self.printer, b"private", "photo.jpg", media="paper", sha256=self.sha)
            admin.state.job_uploads.items["photo"] = private, time.monotonic() + 100
            self.assertEqual(api.get("/manage/files/staged/" + self.sha + "/download").status_code, 404)
        with patch.object(app, "history", self.history), TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as client:
            with patch.object(app, "can_manage", return_value=False):
                self.assertNotIn("organization", client.get("/api/v1/files").json())
            with patch.object(app, "can_manage", return_value=True):
                value = client.get("/api/v1/files").json()["organization"]
                self.assertEqual(value["folders"][0]["name"], "私人项目")

    def test_organization_is_persistent_and_independent_of_archive_and_queue(self):
        import file_folders as folders
        from fastapi import HTTPException
        rid = self.attach("存档", self.raw, 2, 1)
        queue = self.history.edit_queue("test", 0, add=dict(task="复打", record=rid, plate=2))
        self.assertEqual(folders.read(self.history), dict(revision=0, folders=[], placements={}))
        def edit(revision, action, **fields):
            return folders.change(self.history, dict(revision=revision, action=action, **fields))
        edit(0, "create", name=" 部件 ", parent=0)
        edit(1, "create", name="Test", parent=1)
        for action, fields in [("create", dict(name="test", parent=1)),
                               ("create", dict(name="../bad", parent=0)),
                               ("create", dict(name=" ", parent=0)),
                               ("edit", dict(id=1, name="部件", parent=2)),
                               ("move", dict(files=[self.sha, "bad"], parent=1)),
                               ("move", dict(files=[], parent=1)),
                               ("move", dict(files=[self.sha], parent=3)),
                               ("remove", dict(id=1)), ("remove", dict(id=True))]:
            with self.assertRaises(HTTPException):
                edit(2, action, **fields)
        with self.assertRaises(HTTPException) as conflict:
            edit(1, "remove", id=2)
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(folders.read(self.history)["revision"], 2)
        edit(2, "move", files=[self.sha, "b" * 64], parent=2)
        edit(3, "edit", id=2, name="样品", parent=0)
        restored = History(self.history.path)
        self.addCleanup(lambda: restored.db.close())
        state = folders.read(restored)
        self.assertEqual(state["folders"], [dict(id=1, name="部件", parent=0), dict(id=2, name="样品", parent=0)])
        self.assertEqual(state["placements"], {self.sha: 2, "b" * 64: 2})
        edit(4, "edit", id=2, name="子目录", parent=1)
        self.assertEqual(edit(5, "remove", id=2)["placements"][self.sha], 1)
        self.assertEqual(edit(6, "move", files=[self.sha], parent=0)["placements"], {"b" * 64: 1})
        self.assertEqual(edit(7, "remove", id=1)["placements"], {})
        self.assertEqual(self.history.archived(rid).buf.getvalue(), self.raw)
        self.assertEqual(self.history.print_queues(["test"])["test"], queue)
        self.assertEqual(len(self.history.files(self.names)), 1)

    def test_single_record_is_sanitized_and_available_past_first_page(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app
        self.attach("Same", self.raw, 1, 1)
        for stamp in range(5, 37, 2):
            self.history.record([self.event | dict(first=stamp, seen=stamp, identity=str(stamp))])
        with patch.object(app, "history", self.history), TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as client:
            index = client.get("/api/v1/files").json()["items"]
            self.assertEqual(len(index), 1)
            self.assertEqual(index[0]["uses"][0]["record"], 1)
            row = client.get("/api/v1/print-history/1").json()
            self.assertEqual((row["id"], row["task"], row["archived"]), (1, "Same", True))
            self.assertNotIn("identity", row)
            for value in (0, -2, 800, 2**63):
                self.assertEqual(client.get(f"/api/v1/print-history/{value}").status_code, 404)
