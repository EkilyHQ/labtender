"""Only in-memory documents and isolated paired collectors."""
import asyncio
import io
import json
import time
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import Response

import diagnostics
import file_folders
import history_match as matches
import jobs
import mesh
import new_jobs
import print_history
import studio_report
import test_host_plugins as f
from test_new_jobs import sliced


def sample(**kwargs):
    return sliced(extra={"Metadata/plate_1.gcode": None}, **kwargs)


def observe(h, name="Fixture", stamp=100, info=None, state="FINISH", proof=None):
    row = dict(device="test", printer="Test A1", task=name, identity="1",
               state="RUNNING", first=stamp, seen=stamp, progress=10, layer=1, layers=3, errors=[])
    if info:
        row.update(slice=info)
    if proof:
        row.update(proof=proof)
    h.record([row, row | dict(state=state, first=stamp+80, seen=stamp+80)])
    return h.db.execute("SELECT max(id) FROM prints").fetchone()[0]


class MatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await f.Linked.asyncSetUp(self)
        self.db, self.matcher = self.a.db, self.left.plugins.matcher
        self.raw = sample()
        self.sha = sha256(self.raw).hexdigest()
        self.a.printer.snapshot = self.b.printer.snapshot = lambda: dict(kind="3d", state="IDLE", online=True)
        self.enterContext(patch.object(self.left.plugins, "idle", return_value=True))

    async def asyncTearDown(self):
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    def test_exact_calibration_names_and_no_erasure(self):
        for i, name in enumerate(["auto_filament_cali.gcode", "/cache/AUTO_FILAMENT_CALI.GCODE",
                                  "auto_cali_for_user_param.gcode", "auto_cali_for_user.gcode",
                                  "calibrate_motion_precision.gcode", "/sys/CALIBRATE_MOTION_PRECISION.GCODE"]):
            self.assertTrue(diagnostics.is_calibration(name))
            observe(self.db, name, 100+i*90)
        for i, name in enumerate(["auto_filament_cali.gcode.3mf", "auto_filament_cali-v2.gcode",
                                  "my_auto_filament_cali.gcode", "auto_filament_cali.gcode.bak",
                                  "calibrate_motion_precision.gcode.3mf"]):
            self.assertFalse(diagnostics.is_calibration(name))
            observe(self.db, name, 700+i*90)
        self.assertEqual(len(self.matcher.pending()), 5)
        result = studio_report.combine([studio_report.local(self.db, {})], 0, 0)["all"]
        self.assertEqual((result["finished"], result["unlinked"]), (5, 5))
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM prints").fetchone()[0], 12)

    def test_published_nonce_survives_restart_once_without_using_filename_alone(self):
        task = "Fixture-R0123456789ab-" + self.sha[:8]
        for i, mode in enumerate(("success", "rejected", "late", "wrong", "unsigned", "unsent")):
            at = 1000 + i * 500
            proof = (self.sha, 2, "A1", at + 1)
            label = "Fixture-" + self.sha[:8] if mode == "unsigned" else task
            with patch("print_history.time.time", return_value=at):
                self.assertTrue(self.db.reserve_reprint("test", digest=self.sha, task=label))
            if mode != "unsent":
                self.assertEqual(self.db.remember_transfer("test", label, proof, None), mode != "unsigned")
            if mode == "rejected":
                self.db.reject_dispatch("test", self.sha)
            self.db.connection().close()
            self.db.db = None
            self.addCleanup(self.db.connection().close)
            first = observe(self.db, label+"x" if mode == "wrong" else label+".gcode.3mf",
                            at + (130 if mode == "late" else 2))
            observe(self.db, label, at + 100 if mode != "late" else at + 230)
            saved = self.db.connection().execute(
                "SELECT print_id,sha,plate,model FROM slice_proofs WHERE print_id>=?", (first,)).fetchall()
            self.assertEqual([tuple(r) for r in saved],
                             [(first, self.sha, 2, "A1")] if mode == "success" else [])

    async def test_failed_short_hash_and_ambiguous_are_never_attached(self):
        observe(self.db, "Fixture-" + self.sha[:8], 40)
        observe(self.db, "Fixture", 200)
        observe(self.db, "Fixture", 300, dict(sha256=self.sha, plate=2), state="FAILED")
        key = observe(self.db, stamp=410, info=dict(sha256=self.sha, plate=2),
                      proof=("a"*64, 2, "A1", 402))
        self.assertTrue(self.matcher.pending()[0].conflict)
        self.assertEqual(self.matcher.pending()[0].row["id"], key)
        self.db.db.execute("INSERT INTO slice_files VALUES(?,?)", (self.sha, self.raw))
        self.db.db.commit()
        await self.matcher.maintain()
        self.assertEqual(len(self.matcher.pending()), 3)
        self.assertFalse(any(r.automatic for r in self.matcher.pending()))
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM print_files").fetchone()[0], 1)

    async def test_queue_bytes_retained_once_per_hash_missing_file_rechecks(self):
        key = observe(self.db, "Fixture", 150, dict(sha256=self.sha))
        second = observe(self.db, "Fixture", 250, proof=(self.sha, 2, "Bambu Lab A1", 248))
        self.left.reachable.clear()
        await self.matcher.maintain()
        self.assertEqual(len(self.matcher.pending()), 2)
        archive = jobs.Archive(io.BytesIO(self.raw), "Fixture.gcode.3mf", 2)
        self.db.edit_queue("test", 0, add=dict(plate=2, record=None, task="Fixture"), upload=archive)
        before = self.db.queue_details("test")
        await self.matcher.maintain()
        await self.matcher.maintain()
        self.assertEqual(self.db.queue_details("test"), before)
        self.assertFalse(self.matcher.pending(), self.matcher.notes)
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM analysis_queue").fetchone()[0], 1)
        self.db.edit_queue("test", 1, entry=1)
        for idx in (key, second):
            self.assertEqual(self.db.archived(idx).buf.getvalue(), self.raw)
        doc = studio_report.combine([studio_report.local(self.db, {})], 0, 0)["all"]
        self.assertEqual((doc["finished"], doc["unlinked"], doc["pending"]), (2, 0, 2))
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM run_rolls").fetchone()[0], 0)
        self.assertEqual([tuple(r) for r in self.db.db.execute(
            "SELECT first,ended,task FROM prints WHERE id>=? ORDER BY id", (key,))],
            [(150, 230, "Fixture"), (250, 330, "Fixture")])

    async def test_paired_source_offline_recovery_and_purge(self):
        key = observe(self.db, info=dict(sha256=self.sha, plate=2))
        peer = self.b.db
        peer.edit_queue("test", 0, add=dict(plate=2, record=None, task="Queue"),
                        upload=jobs.Archive(io.BytesIO(self.raw), "Queue.gcode.3mf", 2))
        before = peer.queue_details("test")

        @self.b.dashboard.get("/api/v1/files")
        async def files():
            return dict(nodeId=self.b.local["nodeId"], items=peer.files({}))

        self.left.reachable.clear()
        run = self.matcher.pending()[0]
        with self.assertRaises(HTTPException):
            await self.matcher.auto(run)
        self.assertTrue(await self.left.pull(f.B.id))
        self.assertTrue(await self.matcher.auto(run))
        self.assertEqual(self.db.archived(key).buf.getvalue(), self.raw)
        self.assertEqual(peer.queue_details("test"), before)
        self.left.reachable.clear()
        observe(self.db, stamp=200, info=dict(sha256=self.sha, plate=2))
        self.assertTrue(await self.matcher.auto(self.matcher.pending()[0]))
        for action in ("trash", "purge"):
            file_folders.change(self.db, dict(revision=file_folders.read(self.db)["revision"],
                                             files=[self.sha], folders=[], action=action))
        self.assertTrue(all(r.row["removed"] and not r.automatic for r in self.matcher.pending()))
        self.assertTrue(await self.left.pull(f.B.id))
        await self.matcher.maintain()
        self.assertEqual(len(self.matcher.pending()), 2)

    async def test_staged_and_restored_only_with_full_digest(self):
        observe(self.db, info=dict(sha256=self.sha, plate=2))
        doc, _ = new_jobs.inspect_file(self.a.printer, self.raw, "A.3mf")
        token = self.a.admin.state.job_uploads.put(doc)
        await self.matcher.maintain()
        self.a.admin.state.job_uploads.remove(token)
        self.assertFalse(self.matcher.pending())
        another = sample(header="; Recovered")
        digest = sha256(another).hexdigest()
        key = observe(self.db, stamp=500, info=dict(sha256=digest))
        store = SimpleNamespace(original=Mock(return_value=(another, "B.3mf")))
        self.left.replication = SimpleNamespace(store=store, transferring=False)
        await self.matcher.maintain()
        store.original.assert_called_once_with(digest)
        self.assertEqual(self.db.archived(key).info["sha256"], digest)

    async def test_upload_requires_explicit_review_replay_and_no_queue_effects(self):
        url = matches.BASE
        key = observe(self.db, "Fixture")
        before = self.db.queue_details("test")
        rows = (await self.local.get(url)).json()["rows"]
        self.assertEqual(len(rows), 1)
        revision = rows[0]["revision"]
        identity = dict(record=key, revision=revision)
        headers = f.HEAD | {"x-labtender-filename": quote("原切片.3mf")}
        for data in (b"invalid", sample(dual=True)):
            res = await self.local.post(url+"/upload", params=identity, headers=headers, content=data)
            self.assertGreaterEqual(res.status_code, 400)
        response = await self.local.post(url+"/upload", params=identity, headers=headers, content=self.raw)
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual(preview["name"], "原切片.3mf")
        self.assertEqual(preview["plates"], [2])
        self.assertFalse(self.a.admin.state.job_uploads.items)
        data = dict(**identity, token=preview["token"], sha256=self.sha, plate=2, confirm=True)
        for change in (dict(plate=1), dict(plate=True), dict(confirm=False), dict(record=1),
                       dict(revision="0"*64), dict(sha256="a"*64), dict(extra="x")):
            bad = await self.local.post(url+"/confirm", json=data | change)
            self.assertGreaterEqual(bad.status_code, 400, change)
        self.assertEqual(len(self.matcher.pending()), 1)
        res = await self.local.post(url+"/confirm", json=data)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["changed"])
        retry = await self.local.post(url+"/confirm", json=data)
        self.assertFalse(retry.json()["changed"])
        self.assertEqual(self.db.queue_details("test"), before)
        self.assertEqual(self.db.archived(key).info["filename"], "Fixture.gcode.3mf")

    async def test_rejects_corrupt_plate_ambiguous_task_changed_during_review(self):
        observe(self.db, "Fixture")
        run = self.matcher.pending()[0]
        for raw in [sample(corrupt=True), sample(header="; total layer number: 9")]:
            doc = matches.inspect(run, self.a.printer, raw, "x.3mf")
            with self.assertRaises(HTTPException):
                matches.link(self.db, run, doc, 2)
        doc = matches.inspect(run, self.a.printer, self.raw, "x.3mf")
        with self.db.db as db:
            db.execute("UPDATE prints SET task='another' WHERE id=?", (run.row["id"],))
        with self.assertRaises(HTTPException):
            matches.link(self.db, run, doc, 2)
        self.assertTrue(self.matcher.pending())

    async def test_cross_node_review_is_bound_to_authenticated_caller(self):
        key = observe(self.b.db)
        url = self.b.base + matches.BASE
        listing = (await self.local.get(url)).json()
        self.assertFalse(listing["peers"])
        identity = dict(record=key, revision=listing["rows"][0]["revision"])
        receipt = await self.local.post(url + "/upload", params=identity, content=self.raw,
                                        headers=f.HEAD | {"x-labtender-filename": "copy.3mf"})
        self.assertEqual(receipt.status_code, 200, receipt.text)
        post = dict(**identity, plate=2, sha256=self.sha, token=receipt.json()["token"], confirm=True)
        self.assertEqual((await self.remote.post(matches.BASE+"/confirm", json=post)).status_code, 409)
        response = await self.local.post(url + "/confirm", json=post)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.b.db.archived(key).buf.getvalue(), self.raw)
        self.assertIsNone(self.db.original(self.sha))
