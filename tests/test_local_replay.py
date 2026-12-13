import hashlib
import io
import json
import unittest
import zipfile
from types import SimpleNamespace
from threading import Lock
from unittest.mock import patch, Mock

from jobs import CurrentJob, Internal, fetch, matches_local
from print_history import History


def model(title="Dual1", extra=b"", checksum=None):
    data = io.BytesIO()
    gcode = b"; HEADER_BLOCK_START\n; total layer number: 18\n; CHANGE_LAYER\n" + extra
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("3D/3dmodel.model", f'<model xmlns="urn:3mf"><metadata name="Title">{title}</metadata></model>')
        z.writestr("Metadata/project_settings.config", json.dumps({"printer_model": "Bambu Lab X2D"}))
        z.writestr("Metadata/plate_1.gcode", gcode)
        z.writestr("Metadata/plate_1.gcode.md5", checksum or hashlib.md5(gcode).hexdigest())
    return data.getvalue()


class LocalReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.raw = model()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.name = f"sent-{self.digest[:8]}.gcode.3mf"
        self.data = {self.name: self.raw, "other.3mf": model("other")}
        self.files = Internal(None, None)
        self.files.login = Mock()
        self.files.listing = Mock(side_effect=lambda: {k: len(v) for k, v in self.data.items()})
        self.files.download = Mock(side_effect=lambda name, files: io.BytesIO(self.data[name]))
        self.printer = SimpleNamespace(
            info={"id":"x"}, model="X2D", lock=Lock(), code="sample", job_generation=1,
            data=dict(print_type="local",subtask_name="Dual1",gcode_file="/data/Metadata/plate_1.gcode"))
        self.row = dict(online=True, task="Dual1", state="RUNNING", layers=18, layer=6)
        self.printer.snapshot = lambda: self.row
        self.enterContext(patch("jobs.Connection"))
        self.enterContext(patch("jobs.Internal", return_value=self.files))

    async def test_shared_preview_and_archive_keep_source_filename(self):
        db = History(":memory:")
        self.addCleanup(lambda: db.db.close())
        event = self.row | dict(printer="Device",device="x",first=1,seen=1,identity="one",
                                progress=49,errors=[])
        db.record([event])
        job = CurrentJob()
        job.observe(self.printer, self.row)
        job.preserve(self.printer, db)
        await job.saving
        obj = await job.load(self.printer, job.token)
        self.assertEqual(obj.info["filename"], self.name)
        self.assertEqual(self.files.download.call_count, 2)
        db.record([event | dict(state="FINISH",first=2,seen=2)])
        self.assertEqual(db.archived(1,device="x").info["sha256"],self.digest)
        self.assertEqual(db.page({"x"})["items"][0]["task"],"Dual1")
        db.record([event | dict(first=3,seen=3,identity="two",layers=4)])
        with self.assertRaises(ValueError):
            db.attach(2,"x",obj)

    def test_ambiguous_or_incomplete_never_attaches(self):
        self.data["copy.3mf"] = self.raw
        self.assertEqual(fetch(self.printer,"Dual1",1,18).info["sha256"],self.digest)
        self.data["copy.3mf"] = model(extra=b"other")
        with self.assertRaisesRegex(ValueError,"Ambiguous"):
            fetch(self.printer,"Dual1",1,18)
        self.data["copy.3mf"] = model(checksum="bad")
        with self.assertRaisesRegex(ValueError,"checksum"):
            fetch(self.printer,"Dual1",1,18)
        self.files.listing.side_effect = [{self.name:len(self.raw)},{}]
        with self.assertRaisesRegex(ValueError,"changed"):
            fetch(self.printer,"Dual1",1,18)

    def test_exact_title_plate_model_layers_and_strict_send(self):
        for args in [("dual1",1,18,"X2D"), ("Dual1",2,18,"X2D"),
                     ("Dual1",1,19,"X2D"), ("Dual1",1,18,"A1")]:
            self.assertFalse(matches_local(io.BytesIO(self.raw),*args))
        self.files.download.side_effect = ValueError("missing")
        with self.assertRaises(ValueError):
            fetch(self.printer,"Dual1",1)
        self.files.download.assert_called_once_with("Dual1.gcode.3mf")
        self.files.listing.assert_not_called()

    def test_only_history_directory_is_eligible(self):
        client = Internal.__new__(Internal)
        client.request = Mock(return_value=[({"file_lists":[dict(name=self.name,
            path=root+self.name,size=len(self.raw)) for root in
            ("/userdata/model/history/", "/userdata/model/bbl/bbl-n6/")]}, b"")])
        self.assertEqual(client.listing(),{self.name:len(self.raw)})

    async def test_late_telemetry_and_repeat_panel_start(self):
        job = CurrentJob()
        self.printer.data.update(gcode_file="", plate_idx="1")
        job.observe(self.printer, self.row | dict(layers=None))
        token = job.token
        job.observe(self.printer, self.row)
        self.assertNotEqual(token, job.token)
        obj = await job.load(self.printer, job.token)
        self.assertEqual(obj.info["sha256"], self.digest)
        self.printer.job_generation += 1
        self.data[self.name] = model("unrelated")
        self.data["another.3mf"] = model(extra=b"changed")
        job.observe(self.printer, self.row)
        second = await job.load(self.printer, job.token)
        self.assertEqual(second.info["filename"], "another.3mf")
        self.assertNotEqual(second.info["sha256"], self.digest)
