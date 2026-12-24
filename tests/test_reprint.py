"""Synthetic archives, isolated SQLite and fake transports only."""
import asyncio
import hashlib
import io
import json
import time
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import jobs
import reprint
from admin import management
from print_history import History
from printers import Printer


def archive(dual=False, model=None, broken=False, plate=2, name="Fixture"):
    buf = io.BytesIO()
    path = f"Metadata/plate_{plate}.gcode"
    count = 2 if dual else 1
    project = dict(
        printer_model=model or ("Bambu Lab X2D" if dual else "Bambu Lab A1"),
        nozzle_diameter=["0.4"] * count,
        physical_extruder_map=["1", "0"] if dual else ["0"],
        filament_type=["PLA", "PETG", "PLA"],
        curr_bed_type="Textured PEI Plate",
    )
    xml = f"""<config>
    <plate><metadata key="index" value="1"/></plate>
    <plate>
      <metadata key="index" value="{plate}"/>
      <metadata key="prediction" value="1609"/>
      <metadata key="filament_maps" value="1 1 {count}"/>
      <metadata key="nozzle_diameters" value="{','.join(project['nozzle_diameter'])}"/>
      <filament id="1" type="PLA" used_g="2" tray_info_idx="GFA00" color="#FFFFFF" />
      <filament id="3" type="PLA" used_g="4" tray_info_idx="GFA00" color="#000000" />
    </plate></config>"""
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Metadata/plate_1.gcode", b"; Other")
        z.writestr(path, b"; Fixture")
        z.writestr(path + ".md5", "bad" if broken else hashlib.md5(b"; Fixture").hexdigest())
        z.writestr("Metadata/slice_info.config", xml)
        z.writestr("Metadata/project_settings.config", json.dumps(project))
    return jobs.Archive(buf, name + ".gcode.3mf", plate)


def fake_printer(model="A1"):
    p = Printer.__new__(Printer)
    p.model = model
    p.info = dict(id="test", name="Test", model=model)
    p.lock = Lock()
    p.job_generation = 3
    p.host = "192.0.2.1"
    p.client = Mock(verified=True, serial="SERIAL")
    p.client.publish.return_value.rc = 0
    p.connected = True
    p.updated = p.state_updated = time.time()
    p.updated_tick = p.state_tick = time.monotonic()
    p.requested_tick = p.updated_tick
    p._field_ticks = {}
    unit = dict(id="0", info="11001103", tray=[
        dict(id="0", tray_type="PLA", tray_color="FFFFFFFF", tray_info_idx="GFA00",
             tray_id_name="A00-W1", tray_uuid="PRIVATE"),
        dict(id="1", tray_type="PETG", tray_color="000000FF"),
        dict(id="2", tray_type="PLA", tray_color="3F8E43FF", tray_info_idx="GFA00"),
        dict(id="3", tray_type="PLA", tray_color="000000FF", tray_info_idx="GFA00"),
    ])
    p.data = dict(
        gcode_state="FINISH", sdcard=model == "A1", nozzle_diameter="0.4",
        ams=dict(ams=[unit], tray_exist_bits="7", tray_reading_bits="0"),
        upgrade_state=dict(status="IDLE"), print_error=0,
    )
    if model == "X2D":
        p.data.update(
            device=dict(nozzle=dict(info=[dict(id=i, diameter=0.4) for i in [0, 1]])),
            vir_slot=[dict(id="255", tray_type="PLA", tray_color="000000FF",
                           tray_info_idx="GFA00")],
        )
    return p


def populate(history, obj):
    event = dict(device="test", printer="Test", task=obj.info["filename"].removesuffix(".gcode.3mf"),
                 identity="001", state="RUNNING", first=10, seen=10, progress=85,
                 layer=2, layers=3, errors=[])
    history.record([event])
    history.attach(1, "test", obj)
    history.record([event | dict(state="CANCELLED", seen=20)])


def cleared_body(post, token, slots):
    result = post("/manage/reprint/bed", {"token": token})
    if result.status_code != 200:
        raise AssertionError(result.text)
    return dict(token=token, check=result.json()["check"], cleared=True, slots=slots, confirmed=True)


class ReprintAPI(unittest.TestCase):
    origin = "http://127.0.0.1:8081"
    headers = {"origin": origin, "x-labtender": "manage"}
    prepare_url = "/manage/reprint/prepare"
    start_url = "/manage/reprint/start"
    request = {"device": "test", "record": 1}

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.history = History(Path(temp.name) / "history.db")
        self.addCleanup(lambda: self.history.db.close())
        populate(self.history, archive())
        self.p = fake_printer()
        self.printers = [self.p]
        app = management({"devices": [], "lan": "192.0.2.0/24"}, self.printers,
                         None, 8081, history=self.history)
        self.client = self.enterContext(TestClient(app, base_url=self.origin, client=("127.0.0.1", 4000)))
        self.upload = self.enterContext(patch("jobs.upload_copy", return_value="unique.gcode.3mf"))
        self.observe = self.enterContext(patch.object(reprint.Reprints, "observe", return_value="accepted"))

    def post(self, url, data):
        return self.client.post(url, json=data, headers=self.headers)

    def prepare(self):
        response = self.post(self.prepare_url, self.request)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def body(self):
        token = self.prepare()["token"]
        self.assertTrue(token)
        return cleared_body(self.post, token, [0, 2])

    queue_url = "/manage/reprint/queue"

    def enqueue(self, revision=0):
        result = self.post(self.queue_url, self.request | {"revision": revision})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_x2d_history_copy_requires_clearance_and_exact_readback(self):
        original = "X2D_Improved_Hook_(Cable Mod) " + "Long_" * 37
        obj = archive(dual=True, name=original)
        p = fake_printer("X2D")
        self.printers[0] = p
        self.enterContext(patch.object(self.history, "archived", return_value=obj))
        self.enterContext(patch.object(self.history, "valid_ticket_source", return_value=True))
        p.code = "mock"
        self.enterContext(patch("jobs.Connection"))
        client = self.enterContext(patch("jobs.Internal")).return_value
        client.listing.return_value = {}
        plan = self.prepare()
        self.assertTrue(plan["canQueue"], plan)
        self.assertEqual(plan["filename"], original + ".gcode.3mf")
        client.upload.assert_not_called()
        target = reprint.archive_name(reprint.runtime(p), obj)
        self.assertRegex(target, r"^[a-zA-Z0-9_-]{1,80}\.gcode\.3mf$")
        self.assertIn(obj.info["sha256"][:8], target)
        client.download.return_value = io.BytesIO(b"wrong")
        client.listing.return_value = {target: 5}
        result = self.post(self.start_url, cleared_body(self.post, plan["token"], [0, 255]))
        self.assertEqual(result.status_code, 502, result.text)
        self.assertEqual(result.json()["reason"], "mismatch")
        client.upload.assert_not_called()
        p.client.publish.assert_not_called()
        client.listing.return_value = {}
        client.download.return_value = io.BytesIO(obj.buf.getvalue())
        result = self.post(self.start_url, cleared_body(self.post, self.prepare()["token"], [0, 255]))
        self.assertEqual(result.status_code, 202, result.text)
        self.assertEqual(client.upload.call_args.args[0], target)
        client.download.assert_called_with(target)
        command = json.loads(p.client.publish.call_args.args[1])["print"]
        self.assertEqual(command["file"], target)
        self.assertEqual(command["url"], "file:///userdata/model/history/" + target)
        self.assertEqual(command["param"], obj.path)
        self.assertEqual(obj.info["filename"], plan["filename"])
        client.listing.return_value = {target: obj.info["size"]}
        self.assertEqual(reprint.transfer(p, obj)[0], target)
        client.upload.assert_called_once()

    def test_queue_while_busy_offline_duplicate_plates_and_restart(self):
        self.p.data["gcode_state"] = "RUNNING"
        plan = self.prepare()
        self.assertIsNone(plan["token"])
        self.assertTrue(plan["canQueue"])
        first = self.enqueue()
        self.assertEqual(first, dict(revision=1, items=[
            dict(id=1, record=1, task="Fixture", plate=2, seconds=1609)
        ]))
        self.assertEqual(self.post(self.queue_url, self.request | {"revision": 0}).status_code, 409)
        self.p.connected = False
        second = self.enqueue(1)
        self.assertEqual([r["id"] for r in second["items"]], [1, 2])
        self.assertEqual(len(self.history.page({"test"})["items"]), 1)
        restored = History(self.history.path)
        self.addCleanup(lambda: restored.db.close())
        self.assertEqual(restored.print_queues(["test"]), {"test": second})
        self.assertFalse(restored.print_queues(["other"]))
        change = dict(device="test", revision=2, entry=2, position=0)
        moved = self.post(self.queue_url, change)
        self.assertEqual([r["id"] for r in moved.json()["items"]], [2, 1])
        self.assertEqual(self.post(self.queue_url, change).status_code, 409)
        self.assertEqual(self.post(self.queue_url, change | {"position": 5, "revision": 3}).status_code, 409)
        remove = dict(device="test", revision=3, entry=2)
        self.assertEqual(self.post(self.queue_url, remove).json()["items"], first["items"])
        self.assertEqual(self.post(self.queue_url, remove).status_code, 409)
        self.assertEqual(self.post(self.queue_url, remove | {"revision": 4, "entry": 1}).json(),
                         dict(revision=5, items=[]))
        self.assertEqual(self.enqueue(5)["items"][0]["id"], 6)
        self.upload.assert_not_called()
        self.p.client.publish.assert_not_called()

    def test_queue_access_scope_and_validation(self):
        item = self.request | {"revision": 0}
        self.assertEqual(self.client.post(self.queue_url, json=item).status_code, 403)
        self.assertEqual(self.client.post(self.queue_url, json=item,
            headers=self.headers | {"origin": "http://example.com"}).status_code, 403)
        for bad in ({"record": True}, {"revision": False}, {"device": 1}, {"entry": 1},
                    {"file": "foo"}, {"position": 0}, {"record": None}, {"revision": -1}):
            self.assertEqual(self.post(self.queue_url, item|bad).status_code, 400)
        for bad in ({"entry": 0}, {"entry": 1, "position": None}, {"entry": 1, "position": False}):
            self.assertEqual(self.post(self.queue_url, dict(device="test", revision=0)|bad).status_code, 400)
        self.assertEqual(self.post(self.queue_url, item | {"device": "other"}).status_code, 404)
        self.assertEqual(self.post(self.queue_url, item | {"record": 3}).status_code, 404)
        with self.history.db as db:
            db.execute("UPDATE prints SET open=1")
        self.assertEqual(self.post(self.queue_url, item).status_code, 404)
        with self.history.db as db:
            db.execute("UPDATE prints SET open=0")
        self.printers[0] = fake_printer("X2D")
        self.assertFalse(self.prepare()["canQueue"])
        self.assertEqual(self.post(self.queue_url, item).status_code, 409)
        self.printers[0] = self.p
        with self.history.db as db:
            db.execute("UPDATE slice_files SET content=x'01'")
        self.assertEqual(self.post(self.queue_url, item).status_code, 409)
        self.assertFalse(self.history.print_queues(["test"]))
        self.upload.assert_not_called()
        self.p.client.publish.assert_not_called()

    def queued_body(self):
        response = self.post(self.prepare_url, self.request | {"entry": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["canQueue"])
        return cleared_body(self.post, response.json()["token"], [0, 2])

    def test_only_confirmed_head_is_consumed(self):
        self.enqueue()
        self.enqueue(1)
        self.assertEqual(self.post(self.prepare_url, self.request | {"entry": 2}).status_code, 409)
        self.assertEqual(self.post(self.prepare_url, self.request | {"entry": True}).status_code, 400)
        body = self.queued_body()
        self.assertEqual(self.post(self.start_url, body|{"confirmed": False}).status_code, 400)
        self.p.client.publish.assert_not_called()
        self.upload.assert_not_called()
        sent=self.post(self.start_url, body)
        self.assertEqual(sent.status_code, 202)
        self.assertEqual(sent.json()["status"], "accepted")
        queue = sent.json()["queue"]
        self.assertEqual([r["id"] for r in queue["items"]], [2])
        self.assertEqual(self.history.print_queues(["test"])["test"], queue)
        self.assertEqual(self.post(self.start_url, body).status_code, 409)
        self.p.client.publish.assert_called_once()

    def test_changing_head_invalidates_confirmation_before_upload(self):
        self.enqueue()
        self.enqueue(1)
        body = self.queued_body()
        self.assertEqual(self.post(self.queue_url, dict(device="test", revision=2, entry=2, position=0)).status_code, 200)
        self.assertEqual(self.post(self.start_url, body).status_code, 409)
        self.upload.assert_not_called()
        self.p.client.publish.assert_not_called()

    def test_rejected_or_failed_transfer_keeps_queue(self):
        first = self.enqueue()
        self.upload.side_effect = OSError
        self.assertEqual(self.post(self.start_url, self.queued_body()).status_code, 502)
        self.assertEqual(self.history.print_queues(["test"])["test"], first)
        self.upload.side_effect = None
        self.observe.return_value = "rejected"
        rejected = self.post(self.start_url, self.queued_body()).json()
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["queue"]["items"], first["items"])

    def test_unknown_receipt_survives_restart_without_replay(self):
        self.enqueue()
        self.p.client.publish.side_effect=OSError()
        response = self.post(self.start_url, self.queued_body()).json()
        self.assertEqual(response["status"], "uncertain")
        self.assertTrue(response["queue"]["items"][0]["review"])
        restored = History(self.history.path)
        self.addCleanup(lambda: restored.db.close())
        self.assertEqual(restored.print_queues(["test"])["test"], response["queue"])
        with patch.object(self.history, "reprint_pending", return_value=False):
            self.assertEqual(self.post(self.prepare_url, self.request | {"entry": 1}).status_code, 409)
        self.p.client.publish.assert_called_once()

    def test_manage_only_rejects_foreign_fields_and_no_side_effects(self):
        self.assertEqual(self.client.post(self.prepare_url, json=self.request).status_code, 403)
        r = self.client.post(self.prepare_url, json=self.request,
                             headers=self.headers | {"origin": "http://elsewhere.test"})
        self.assertEqual(r.status_code, 403)
        for data in [{"record": True}, {"device": 1}, {"file": "abc"}, {"url": "file://example"}]:
            self.assertEqual(self.post(self.prepare_url, self.request | data).status_code, 400)
        body = self.body()
        for data in [{"confirmed": 1}, {"confirmed": False}, {"slots": [True, 0]},
                     {"slots": [0.0, 1]}, {"slots": []}, {"command": "other"}, {"record": 1}]:
            self.assertEqual(self.post(self.start_url, body | data).status_code, 400)
        self.assertEqual(self.client.post(self.start_url, json=body).status_code, 403)
        self.upload.assert_not_called()
        self.p.client.publish.assert_not_called()

    def test_cancelled_archive_no_automatic_substitution_and_no_private_data(self):
        plan = self.prepare()
        self.assertNotIn("PRIVATE", json.dumps(plan))
        self.assertNotIn("SERIAL", json.dumps(plan))
        self.assertEqual(plan["plate"], 2)
        self.assertEqual(plan["bed"], "纹理 PEI 打印板")
        self.assertEqual(plan["reasons"], [])
        white, black = plan["filaments"]
        self.assertEqual(white["suggested"], 0)
        self.assertEqual(white["colorName"], "玉石白")
        self.assertIsNone(black["suggested"])
        self.assertEqual([c["id"] for c in black["choices"]], [0, 2])
        self.p.client.publish.assert_not_called()
        self.upload.assert_not_called()

    def test_ineligible_states_and_mismatched_nozzle(self):
        for state in ["RUNNING", "SLICING", "PREPARE", "PAUSE", "FAILED", "NEW"]:
            self.p.data["gcode_state"] = state
            self.assertIsNone(self.prepare()["token"])
        self.p.data["gcode_state"] = "IDLE"
        for key, value in [("sdcard", False), ("nozzle_diameter", "0.2"), ("nozzle_diameter", None),
                           ("ams_status", 256), ("hms", [{}]), ("print_error", 1),
                           ("upgrade_state", {"status": "UPGRADING"})]:
            with patch.dict(self.p.data, {key: value}):
                self.assertIsNone(self.prepare()["token"])
        for key in ("state_updated", "updated", "connected"):
            with patch.object(self.p, key, 0):
                self.assertIsNone(self.prepare()["token"])
        self.p.client.verified = False
        self.assertIsNone(self.prepare()["token"])
        self.p.client.publish.assert_not_called()
        self.upload.assert_not_called()

    def test_closed_same_printer_and_integrity_required(self):
        for update in ["device='other'", "open=1", "format='image/jpeg'"]:
            with self.history.lock, self.history.db as db:
                db.execute("UPDATE prints SET device='test',open=0,format=NULL")
                db.execute("UPDATE prints SET " + update)
            self.assertEqual(self.post(self.prepare_url, self.request).status_code, 404)
        with self.history.lock, self.history.db as db:
            db.execute("UPDATE prints SET format=NULL")
            db.execute("UPDATE slice_files SET content=x'00'")
        self.assertEqual(self.post(self.prepare_url, self.request).status_code, 409)
        self.upload.assert_not_called()

    def test_slot_validation_before_upload_and_stale_tickets(self):
        for slots in ([0, 1], [0, 3], [0, 254], [0], [0, 2, 2]):
            body = self.body()
            self.assertEqual(self.post(self.start_url, body | {"slots": slots}).status_code, 409)
            self.assertEqual(self.post(self.start_url, body).status_code, 409)
        body = self.body()
        with patch("reprint.time.monotonic", return_value=time.monotonic() + 190):
            self.assertEqual(self.post(self.start_url, body).status_code, 409)
        body = self.body()
        self.p.data["ams"]["ams"][0]["tray"][0]["tray_uuid"] = "NEW"
        self.assertEqual(self.post(self.start_url, body).status_code, 409)
        body = self.body()
        self.printers[0] = fake_printer()
        self.assertEqual(self.post(self.start_url, body).status_code, 409)
        self.upload.assert_not_called()
        self.p.client.publish.assert_not_called()

    def test_same_grade_manual_color_switch_sparse_plate_and_replay_guard(self):
        first, other = self.body(), self.body()
        response = self.post(self.start_url, first)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "accepted")
        self.assertEqual(self.post(self.start_url, first).status_code, 409)
        self.assertEqual(self.post(self.start_url, other).status_code, 409)
        self.assertIsNone(self.prepare()["token"])
        restored = History(self.history.path)
        self.addCleanup(lambda: restored.db.close())
        self.assertTrue(restored.reprint_pending("test"))
        self.assertFalse(restored.reserve_reprint("test"))
        self.upload.assert_called_once()
        self.p.client.publish.assert_called_once()
        call = self.p.client.publish.call_args
        self.assertEqual(call.args[0], "device/SERIAL/request")
        self.assertEqual(call.kwargs, {"qos": 0, "retain": False})
        command = json.loads(call.args[1])["print"]
        self.assertEqual(command["command"], "project_file")
        self.assertEqual(command["param"], "Metadata/plate_2.gcode")
        self.assertEqual(command["url"], "file:///sdcard/unique.gcode.3mf")
        self.assertEqual(command["ams_mapping"], [0, -1, 2])
        self.assertEqual(command["ams_mapping2"][1], {"ams_id": 255, "slot_id": 255})
        self.assertTrue(command["bed_leveling"])
        self.assertTrue(command["use_ams"])
        self.assertEqual(self.p.data["gcode_state"], "FINISH")
        self.assertEqual(len(self.history.page({"test"})["items"]), 1)

    def test_changed_machine_during_transfer_must_not_launch(self):
        def change(p, _, *, deadline):
            p.job_generation += 1
            return "unique.gcode.3mf"
        self.upload.side_effect = change
        self.assertEqual(self.post(self.start_url, self.body()).status_code, 409)
        self.p.client.publish.assert_not_called()

    def test_old_telemetry_requires_new_observation_after_transfer(self):
        def refresh():
            self.p.updated = self.p.state_updated = time.time()
            self.p.updated_tick = self.p.state_tick = time.monotonic()
            self.p.data["gcode_state"] = "PREPARE"
        self.p.state_updated -= 6
        with patch.object(self.p, "refresh", side_effect=refresh) as ask:
            self.assertEqual(self.post(self.start_url, self.body()).status_code, 409)
        ask.assert_called_once()
        self.p.client.publish.assert_not_called()

    def test_storage_or_device_replacement_during_confirmation(self):
        body = self.body()
        with self.history.lock, self.history.db as db:
            db.execute("UPDATE prints SET slice=json_set(slice,'$.filename','other.gcode.3mf')")
        self.assertEqual(self.post(self.start_url, body).status_code, 409)
        self.upload.assert_not_called()
        self.p.client.publish.assert_not_called()

    def test_transfer_error_and_ambiguous_submission(self):
        self.upload.side_effect = OSError("PRIVATE")
        with self.assertLogs("uvicorn.error", level="WARNING") as logs:
            response = self.post(self.start_url, self.body())
        self.assertEqual(response.status_code, 502)
        self.assertIs(response.json()["sent"], False)
        self.assertIn("storage=card stage=upload reason=failed", logs.output[0])
        self.assertNotIn("PRIVATE", response.text + str(logs.output))
        self.p.client.publish.assert_not_called()
        self.upload.side_effect = None
        self.p.client.publish.side_effect = OSError
        self.assertEqual(self.post(self.start_url, self.body()).json()["status"], "uncertain")
        self.p.client.publish.assert_called_once()
        self.assertIsNone(self.prepare()["token"])


class ArchiveVerification(unittest.TestCase):
    def test_invalid_plate_or_slicer_checksum(self):
        with self.assertRaises(ValueError):
            reprint.slice_plan(archive(broken=True))
        obj = archive()
        obj.info["plate"] = 0
        with self.assertRaises(ValueError):
            reprint.slice_plan(obj)
        p = fake_printer()
        _, reasons, _ = reprint.inspect(p, reprint.slice_plan(archive(model="Wrong")))
        self.assertTrue(any("机型" in r for r in reasons))

    def test_unique_ftps_copy_and_readback(self):
        obj = archive()
        # A Mock would keep the exported memoryviews alive after the archive closes.
        chunks = []
        channel = SimpleNamespace(sendall=lambda chunk: chunks.append(bytes(chunk)))
        with (patch("jobs.Connection") as connection, patch("jobs.external_session") as session,
              patch("jobs.external", return_value=obj.buf) as verify):
            ftp = session.return_value.__enter__.return_value
            ftp.transfercmd.return_value.__enter__.return_value = channel
            printer = SimpleNamespace(code="example")
            name = jobs.upload_copy(printer, obj)
            self.assertNotEqual(name, obj.info["filename"])
            self.assertIn(obj.info["sha256"][:8], name)
            ftp.transfercmd.assert_called_once_with("STOR /" + name)
            self.assertEqual(chunks, [obj.buf.getvalue()])
            verify.assert_called_once_with(connection.return_value, printer.code, name)
            verify.return_value = io.BytesIO(b"incomplete")
            with self.assertRaises(ValueError):
                jobs.upload_copy(printer, obj)

    def test_remaining_is_display_only_and_requires_supported_readings(self):
        p = fake_printer("X2D")
        plan = reprint.slice_plan(archive(dual=True))
        ams = p.data["ams"]
        tray = ams["ams"][0]["tray"][0]
        tray["remain"] = 67
        p.data["vir_slot"][0]["remain"] = 100
        rows, _, stamp = reprint.inspect(p, plan)
        self.assertNotIn("remaining", rows[0]["choices"][0])
        ams["tray_is_bbl_bits"] = "1"
        for value in (67, 0, 100, -1):
            tray["remain"] = value
            rows, _, current = reprint.inspect(p, plan)
            self.assertEqual(stamp, current)
            self.assertEqual(rows[0]["choices"][0].get("remaining"), value if value >= 0 else None)
            self.assertNotIn("remaining", rows[1]["choices"][0])

    def test_cross_nozzle_colors_are_explained_but_never_offered(self):
        p = fake_printer("X2D")
        plan = reprint.slice_plan(archive(dual=True))
        external = p.data["vir_slot"][0]
        self.assertEqual(reprint.normalize(p.data, "X2D")["materials"][-1]["label"], "外置 2")
        ams = p.data["ams"]["ams"][0]["tray"][0]
        ams["tray_color"], external["tray_color"] = external["tray_color"], ams["tray_color"]
        rows, _, _ = reprint.inspect(p, plan)
        self.assertEqual([r["suggested"] for r in rows], [None, None])
        self.assertEqual([r["otherNozzle"]["number"] for r in rows], [1, 2])
        self.assertEqual([s["id"] for s in rows[1]["choices"]], [255])
        self.assertNotIn(255, [s["id"] for s in rows[0]["choices"]])
        p.data["vt_tray"] = p.data.pop("vir_slot")[0]
        self.assertEqual(reprint.inspect(p, plan)[0][1]["choices"], [])
        p.data["device"]["extruder"] = dict(info=[dict(id=0, snow=0xFF00, info=2)])
        self.assertEqual(reprint.inspect(p, plan)[0][1]["choices"], rows[1]["choices"])

    def test_internal_both_physical_tools_and_exact_file(self):
        p = fake_printer("X2D")
        obj = archive(dual=True)
        plan = reprint.slice_plan(obj)
        rows, issues, _ = reprint.inspect(p, plan)
        self.assertEqual(issues, [])
        self.assertEqual([r["suggested"] for r in rows], [0, 255])
        self.assertEqual([c["id"] for c in rows[1]["choices"]], [255])
        with patch("jobs.fetch", return_value=obj) as fetch, patch("jobs.upload_copy") as upload:
            name, url = reprint.transfer(p, obj)
            self.assertEqual(url, "file:///userdata/model/history/Fixture.gcode.3mf")
            fetch.assert_called_once_with(p, name, 2)
            command = reprint.command_for(plan, [0, 255], obj.path, name, url, "1")
            self.assertEqual(command["ams_mapping"], [0, -1, -1])
            self.assertEqual(command["ams_mapping2"][2], {"ams_id": 255, "slot_id": 0})
            fetch.return_value = archive()
            with self.assertRaises(HTTPException):
                reprint.transfer(p, obj)
            fetch.side_effect = TimeoutError
            with self.assertRaises(HTTPException):
                reprint.transfer(p, obj)
            upload.assert_not_called()
        p.data["ams"]["ams"][0].pop("info")
        self.assertTrue(reprint.inspect(p, plan)[1])

    def test_matching_reply_only_never_fakes_current_job(self):
        p = fake_printer()
        p.dispatch = dict(sequence="42", status="sent")

        def reply(sequence, result):
            body = {"print": dict(sequence_id=sequence, result=result,
                                  command="project_file", subtask_name="Not a report")}
            p.receive(None, None, SimpleNamespace(payload=json.dumps(body)))

        reply("99", "success")
        self.assertEqual(p.dispatch["status"], "sent")
        reply(42, "FAIL")
        self.assertEqual(p.dispatch["status"], "rejected")
        self.assertNotIn("subtask_name", p.data)
        self.assertEqual(p.data["gcode_state"], "FINISH")


class Concurrency(unittest.IsolatedAsyncioTestCase):
    async def test_unsolicited_receipts_and_device_reports(self):
        p = fake_printer()
        p.data.update(subtask_name="old", gcode_state="RUNNING")
        p.connected = False
        self.assertEqual(await reprint.Reprints.observe(p, {"status": "sent"}, "new"), "uncertain")
        p.connected = True
        p.data["subtask_name"] = "new"
        self.assertEqual(await reprint.Reprints.observe(p, {"status": "sent"}, "new"), "started")
        self.assertEqual(await reprint.Reprints.observe(p, {"status": "rejected"}, "new"), "rejected")

    async def test_one_transfer_across_two_operators(self):
        p = fake_printer()
        history = History(":memory:")
        self.addCleanup(lambda: history.db.close())
        populate(history, archive())
        service = reprint.Reprints(history, [p], asyncio.Lock())
        first = await service.prepare("test", 1)
        other = await service.prepare("test", 1)
        with (patch("jobs.upload_copy", return_value="test.gcode.3mf") as upload,
              patch.object(service, "observe", return_value="started")):
            checks = [await service.check_bed(t["token"]) for t in (first, other)]
            results = await asyncio.gather(
                *(service.start(t["token"], [0, 2], c["check"]) for t, c in zip((first, other), checks)),
                return_exceptions=True,
            )
        self.assertEqual(results[0], {"status": "started"})
        self.assertIsInstance(results[1], HTTPException)
        upload.assert_called_once()
        p.client.publish.assert_called_once()
