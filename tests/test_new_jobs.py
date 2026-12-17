"""In-memory jobs and fake transports. Tests must never contact a printer."""
import hashlib
import io
import json
import plistlib
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

from fastapi.testclient import TestClient

import jobs
import new_jobs
import photo_print
import reprint
from admin import management
from photo import Photo
from print_history import History, QueueConflict
from test_reprint import archive, fake_printer, cleared_body


def sliced(dual=False, *, override=None, corrupt=False, header="", extra=None):
    obj = archive(dual=dual)
    with zipfile.ZipFile(obj.buf) as z:
        parts = {path: z.read(path) for path in z.namelist()}
    p = json.loads(parts["Metadata/project_settings.config"])
    p.update(filament_ids=["GFA00", "GFG00", "GFA00"],
             filament_colour=["#FFFFFF", "#AAAAAA", "#000000"])
    gcode = (f'; printer_model = {p["printer_model"]}\n; filament_type = PLA;PETG;PLA\n'
             '; filament_ids = GFA00;GFG00;GFA00\n; filament_colour = #FFFFFF;#AAAAAA;#000000\n'
             + header + '\nG1 X1 E0.1\n').encode()
    p.update(override or {})
    parts["Metadata/project_settings.config"] = json.dumps(p)
    path = "Metadata/plate_2.gcode"
    parts[path] = gcode
    parts[path + ".md5"] = "bad" if corrupt else hashlib.md5(gcode).hexdigest()
    if extra:
        parts.update(extra)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, contents in parts.items():
            if contents is not None:
                z.writestr(name, contents)
    return buf.getvalue()


def jpeg(w=1200, h=1800):
    # Canvas marker layout. Decoding and rendering real image data is covered in Playwright.
    def segment(code, data):
        return b"\xff" + struct.pack(">BH", code, len(data) + 2) + data
    return (b"\xff\xd8" + segment(0xdb, bytes(65)) + segment(0xc4, bytes(17))
            + segment(0xc0, struct.pack(">BHHB", 8, h, w, 3) + bytes(9))
            + segment(0xda, bytes(10)) + b"\x22\x33\xff\x00\x88\xff\xd9")


class UploadAPI(unittest.TestCase):
    origin = "http://127.0.0.1:8081"
    headers = {"origin": origin, "x-labtender": "manage"}
    start = "/manage/reprint/start"
    prepare = "/manage/reprint/prepare"
    queue = "/manage/reprint/queue"
    photo_start = "/manage/jobs/photo/start"
    paper = "na_index-4x6_4x6in"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.history = History(Path(tmp) / "prints.db")
        self.addCleanup(lambda: self.history.db and self.history.db.close())
        self.p = fake_printer()
        self.p.job = jobs.CurrentJob()
        self.other = fake_printer("X2D")
        self.other.job = jobs.CurrentJob()
        self.other.info["id"] = "dual"
        self.photo = Photo(dict(id="photo", name="Test photo", host="192.0.2.8",
                                ipp_uuid="16d380bd-095d-48a0-bc13-60390d331974"))
        self.printers = [self.p, self.other, self.photo]
        self.client = self.make_client()
        self.ftps = self.enterContext(patch("jobs.upload_copy", return_value="copy.gcode.3mf"))
        self.internal = self.enterContext(patch("jobs.upload_internal", return_value="new.gcode.3mf"))
        self.observe = self.enterContext(patch.object(reprint.Reprints, "observe", return_value="accepted"))
        self.ipp = self.enterContext(patch.object(photo_print, "ipp", return_value=[{"job-id": 8}]))
        self.state = dict(state="IDLE", accepting=True, ribbon=55, errors=[], media=self.paper)
        self.photo.read_status = Mock(return_value=(
            self.state, self.photo.ipp_uuid, "document-format-supported (1setOf mimeMediaType) = image/urf,image/jpeg\n"
        ))

    def make_client(self, demo=False):
        app = management({"devices": [], "lan": "192.0.2.0/24"}, self.printers,
                         None, 8081, demo=demo, history=self.history)
        return self.enterContext(TestClient(app, base_url=self.origin, client=("127.0.0.1", 4600)))

    def test_library_attachment(self):
        raw = b"arbitrary payload"
        response = self.client.post("/manage/files/upload?folder=0", content=raw,
            headers=self.headers | {"content-type":"application/octet-stream",
                                    "x-labtender-filename":quote("设计.step")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["attachment"])
        item = next(f for f in self.history.files({}, retained=True) if f.get("attachment"))
        self.assertEqual(item["uses"][0]["filename"], "设计.step")
        self.assertEqual(self.history.original(item["sha256"]), raw)

    def test_direct_library_upload(self):
        from file_folders import read, change
        folder = change(self.history, dict(action="create", revision=read(self.history)["revision"],
                                          parent=0, name="Models"))["folders"][0]["id"]
        def send(raw, parent=folder):
            return self.client.post(f"/manage/files/upload?folder={parent}", content=raw,
                headers=self.headers | {"content-type":"application/octet-stream",
                                        "x-labtender-filename":quote("把手.3mf")})
        raw = sliced()
        self.assertEqual(send(sliced(corrupt=True)).status_code,400)
        self.assertEqual(send(sliced(extra={"Metadata/plate_2.gcode.md5": None})).status_code,400)
        self.assertEqual(self.client.post("/manage/files/upload", content=raw).status_code,403)
        self.assertEqual(send(raw,9999).status_code,409)
        self.assertEqual(self.history.files({},retained=True),[])
        result = send(raw)
        self.assertEqual(result.status_code,200,result.text)
        sha = hashlib.sha256(raw).hexdigest()
        self.assertEqual(self.history.original(sha),raw)
        self.assertFalse(send(raw,0).json()["added"])
        self.assertEqual(read(self.history)["placements"][sha],folder)
        item, = self.history.files({},retained=True)
        self.assertFalse(item.get("project"))
        self.assertEqual(item["uses"][0]["source"],"web")
        self.assertEqual(item["uses"][0]["filename"],"把手.3mf")
        self.assertEqual(self.history.print_queues(["test"]),{})
        self.ftps.assert_not_called()

    def test_stl_library_save_keeps_original_and_rejects_invalid_file(self):
        path = "/manage/files/projects"
        headers = self.headers | {"content-type": "application/octet-stream", "x-labtender-filename": "part.stl"}
        self.assertEqual(self.client.post(path, content=b"invalid", headers=headers).status_code, 400)
        raw = b"solid example\nendsolid example"
        response = self.client.post(path, content=raw, headers=headers)
        self.assertEqual(self.history.original(response.json()["sha256"]), raw)
        self.assertEqual(self.history.files({}, retained=True)[0]["uses"][0]["filename"], "part.stl")

    def test_unsliced_project_saved_only_on_request(self):
        from test_model_mesh import PART, ROOT, PLATES
        from file_folders import change, read
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("3D/3dmodel.model", ROOT)
            z.writestr("3D/Objects/part.model", PART)
            z.writestr("Metadata/model_settings.config", PLATES)
            z.writestr("Metadata/project_settings.config", json.dumps({"printer_model": "Bambu Lab A1"}))
        raw = buf.getvalue()
        name = "把手.3mf"
        sha = hashlib.sha256(raw).hexdigest()
        detected = self.upload(raw, name=name).json()
        self.assertEqual(detected["plates"], [2])
        self.assertTrue(detected["project"])
        self.assertNotIn("upload", detected)
        self.assertIsNone(self.history.original(sha))
        path = "/manage/files/projects"
        def save(data):
            return self.client.post(path,content=data,headers=self.headers | {
                "x-labtender-filename":quote(name),"content-type":"application/octet-stream"})
        self.assertEqual(self.client.post(path, content=raw).status_code, 403)
        upload = self.client.post("/manage/files/upload", content=raw, headers=self.headers | {
            "x-labtender-filename": quote(name), "content-type":"application/octet-stream"})
        self.assertTrue(upload.json()["project"])
        self.assertTrue(upload.json()["added"])
        self.assertFalse(save(raw).json()["added"])
        self.assertEqual(save(sliced()).status_code,400)
        self.assertEqual(save(b"invalid").status_code,400)
        self.assertEqual(self.history.files({}), [])
        with self.history.lock:
            self.history.db.close()
            self.history.db = None
        self.assertEqual(self.history.original(sha),raw)
        item, = self.history.files({},retained=True)
        self.assertTrue(item["project"])
        self.assertEqual(item["uses"][0]["filename"],name)
        self.assertEqual(self.history.print_queues(["test"]),{})
        self.assertEqual(self.history.connection().execute("select count(*) from prints").fetchone()[0],0)
        for action in ("trash", "restore", "trash", "purge"):
            change(self.history, dict(action=action, revision=read(self.history)["revision"],
                                      files=[sha], folders=[]))
            if action == "trash":
                self.assertEqual(save(raw).status_code, 409)
            if action == "restore":
                self.assertEqual(self.history.original(sha), raw)
        self.assertIsNone(self.history.original(sha))
        self.assertEqual(self.history.files({},retained=True), [])
        with zipfile.ZipFile(buf,"a") as z:
            z.writestr("Metadata/plate_2.gcode","G1")
        self.assertEqual(self.upload(buf.getvalue(),name=name).status_code,400)

    def upload(self, data, device="test", name="底座.gcode.3mf", client=None, headers=None):
        return (client or self.client).post("/manage/jobs/upload", params={"device":device, "media":self.paper},
            content=data, headers=self.headers | {"content-type": "application/octet-stream",
                "x-labtender-filename": quote(name)} | (headers or {}))

    def post(self, route, data):
        return self.client.post(route, json=data, headers=self.headers)

    def document(self, dual=False, **opts):
        device = "dual" if dual else "test"
        response = self.upload(sliced(dual, **opts), device)
        self.assertEqual(response.status_code, 200, response.text)
        info = response.json()
        self.assertEqual(info["model"], "Bambu Lab X2D" if dual else "Bambu Lab A1")
        self.assertEqual(info["plates"], [2])
        return dict(upload=info["upload"], plate=2, device=device)

    def test_upload_preview_is_plate_bound_sanitized_and_not_a_ticket(self):
        key = self.document(header="; PRIVATE_GCODE\n; CHANGE_LAYER\n; Z_HEIGHT: 0.2\nG1 X2 Y1 E1")
        doc = self.client.app.state.job_uploads.get(key["upload"], self.p)
        url = "/manage/jobs/paths"
        self.assertEqual(self.client.post(url, json=key).status_code, 403)
        self.assertEqual(self.post(url, key | {"device": "dual"}).status_code, 409)
        self.assertEqual(self.post(url, key | {"plate": 1}).status_code, 400)
        self.assertEqual(self.post(url, key | {"plate": True}).status_code, 400)
        with patch.object(self.history.paths, "read", side_effect=AssertionError("persistent cache")):
            plan = self.post(self.prepare, key).json()
            info = plan["preview"]
            self.assertEqual(info["sha256"], doc.sha256)
            self.assertEqual(info["plate"], 2)
            self.assertEqual(info["slice"], doc.slices[2])
            self.assertNotIn(key["upload"], json.dumps(info))
            response = self.post(url, key)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-encoding"], "gzip")
            self.assertIn(b"L\nZ0.2\nG1 X2 Y1 E1", response.content)
            self.assertNotIn(b"PRIVATE", response.content)
        self.assertFalse(self.history.paths.path.exists())
        self.assertEqual(self.history.print_queues(["test"]), {})
        self.post("/manage/jobs/discard", {"upload": key["upload"]})
        self.assertEqual(self.post(url, key).status_code, 409)
        self.p.client.publish.assert_not_called()

    def test_temporary_and_queue_download_expire_without_touching_prints(self):
        job = self.document()
        doc = self.client.app.state.job_uploads.get(job["upload"], self.p)
        url = f"/manage/files/staged/{doc.sha256}/download"
        self.assertEqual(self.client.get(url, headers={"host": "wrong"}).status_code, 403)
        self.assertEqual(self.client.get(url).content, doc.data)
        self.assertEqual(self.client.get(url.replace(doc.sha256, job["upload"])).status_code, 404)
        self.assertEqual(self.post(self.queue, job | {"revision": 0}).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 404)
        queue = "/manage/files/queue/test/1/download"
        response = self.client.get(queue)
        self.assertEqual(response.content, doc.data)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn(quote("底座.gcode.3mf"), response.headers["content-disposition"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.client.get(queue.replace("test", "dual")).status_code, 404)
        self.assertEqual(self.post(self.queue, dict(device="test", revision=1, entry=1)).status_code, 200)
        self.assertEqual(self.client.get(queue).status_code, 404)
        self.p.client.publish.assert_not_called()

    def test_live_original_requires_exact_active_cached_job(self):
        obj = archive()
        job = self.p.job
        job.archive = obj
        key = "b" * 24
        with patch.object(job, "current", side_effect=lambda printer, token: token == key), \
                patch.object(job, "load", side_effect=AssertionError("no fetch")):
            url = f"/manage/files/job/test/{key}/download"
            self.assertEqual(self.client.get(url).content, obj.buf.getvalue())
            self.assertEqual(self.client.get(url.replace(key, "d" * 24)).status_code, 404)
            job.archive = None
            self.assertEqual(self.client.get(url).status_code, 404)
        self.p.client.publish.assert_not_called()

    def test_management_demo_paths_size_limits(self):
        data = sliced()
        for patch_headers in ({"origin": "http://untrusted"}, {"x-labtender":"no"}, {"content-type":"application/json"}):
            self.assertEqual(self.upload(data, headers=patch_headers).status_code, 403)
        self.assertEqual(self.upload(data, client=self.make_client(demo=True)).status_code, 403)
        self.assertEqual(self.upload(data, "other").status_code, 404)
        self.assertEqual(self.upload(data, name="../test.3mf").status_code, 400)
        self.assertEqual(self.upload(data, name="model.gcode").status_code, 400)
        self.assertEqual(self.upload(data, headers={"content-length":str(jobs.LIMIT+1)}).status_code, 413)
        with patch.object(jobs, "LIMIT", 100):
            self.assertEqual(self.upload(iter([b"1"*50,b"2"*60])).status_code, 413)
        for bad in (b"", b"text", data[:55], sliced(extra={"../a":b"bad"}),
                    sliced(extra={"Metadata/plate_2.gcode":None}),
                    sliced(extra={"Metadata/slice_info.config":"<!DOCTYPE a><a/>"})):
            self.assertEqual(self.upload(bad).status_code, 400)
        self.assertEqual(self.upload(data, "dual").status_code, 409)
        self.assertEqual(self.upload(sliced(True)).status_code, 409)
        self.assertEqual(self.upload(sliced(override={"nozzle_diameter": ["0.4","0.4"]})).status_code, 409)
        self.ftps.assert_not_called()
        self.internal.assert_not_called()

    def test_wrong_plate_conflicting_metadata_and_checksum_never_queue(self):
        doc = self.document()
        for patch_doc in ({"plate": False}, {"record": 1}, {"plate": 1}, {"upload": None}):
            self.assertEqual(self.post(self.prepare, doc | patch_doc).status_code, 400)
        self.assertEqual(self.post(self.prepare, doc | {"device":"dual"}).status_code, 409)
        for opts in ({"corrupt":True}, {"header":"; printer_model = Bambu Lab A1 mini"},
                     {"header":"; nozzle_diameter = 0.2"}, {"override":{"filament_colour":["#FF0000"]*3}},
                     {"override":{"filament_ids":["GFA01"]*3}}, {"header":"; filament_map = 2,2,2"}):
            doc = self.document(**opts)
            self.assertEqual(self.post(self.prepare, doc).status_code, 409)
            self.assertEqual(self.post(self.queue, doc | {"revision":0}).status_code, 409)
        self.p.client.publish.assert_not_called()
        self.ftps.assert_not_called()

    def test_direct_print_confirmation_matching_and_spool_change(self):
        doc = self.document()
        plan = self.post(self.prepare, doc).json()
        self.assertEqual([m["suggested"] for m in plan["filaments"]], [0,None])
        self.assertEqual(plan["filaments"][0]["materialName"], "PLA Basic")
        self.assertNotIn("PRIVATE", str(plan))
        self.ftps.assert_not_called()
        send = cleared_body(self.post, plan["token"], [0, 2])
        self.assertEqual(self.post(self.start, send | {"confirmed":False}).status_code,400)
        self.assertEqual(self.post(self.start, send | {"slots":[0,1]}).status_code,409)
        send = cleared_body(self.post, self.post(self.prepare, doc).json()["token"], [0, 2])
        self.p.data["ams"]["ams"][0]["tray"][0]["tray_uuid"]="REPLACED"
        self.assertEqual(self.post(self.start, send).status_code,409)
        self.ftps.assert_not_called()
        send = cleared_body(self.post, self.post(self.prepare, doc).json()["token"], [0, 2])
        self.assertEqual(self.post(self.start, send).json()["status"], "accepted")
        self.assertEqual(self.post(self.start, send).status_code,409)
        self.assertEqual(self.post(self.prepare, doc).status_code,409)
        self.ftps.assert_called_once()
        cmd=json.loads(self.p.client.publish.call_args.args[1])["print"]
        self.assertEqual(cmd["ams_mapping"],[0,-1,2])
        self.assertEqual(cmd["param"], "Metadata/plate_2.gcode")

    def test_discard_or_expiration_prevents_dispatch(self):
        doc=self.document()
        plan=self.post(self.prepare,doc).json()
        request = cleared_body(self.post, plan["token"], [0, 2])
        self.assertEqual(self.post("/manage/jobs/discard", {"upload":doc["upload"]}).status_code,200)
        self.assertEqual(self.post(self.start, request).status_code,409)
        with patch.object(new_jobs,"TTL",0):
            doc=self.document()
            self.assertEqual(self.post(self.prepare,doc).status_code,409)
        self.ftps.assert_not_called()

    def test_persistent_busy_queue_head_uses_staged_data_and_no_fake_history(self):
        self.other.data["gcode_state"]="RUNNING"
        doc=self.document(True)
        preview=self.post(self.prepare,doc).json()
        self.assertIsNone(preview["token"])
        self.assertTrue(preview["canQueue"])
        self.assertEqual([row["tool"] for row in preview["filaments"]],[1,0])
        self.assertEqual([row["suggested"] for row in preview["filaments"]],[0,255])
        self.assertEqual(self.post(self.queue,doc | {"revision":2}).status_code,409)
        q=self.post(self.queue,doc | {"revision":0}).json()
        self.assertEqual(q["items"],[dict(id=1,record=None,task="底座",seconds=1609,plate=2)])
        self.assertEqual(self.post(self.queue,doc | {"revision":1}).status_code,409)
        self.internal.assert_not_called()
        self.other.client.publish.assert_not_called()
        restored=History(self.history.path)
        self.addCleanup(lambda: restored.db.close())
        self.assertEqual(restored.print_queues(["dual"])["dual"],q)
        self.assertEqual(restored.queued_upload("dual",1).info["plate"],2)
        self.assertEqual(restored.page({"dual"})["items"],[])
        self.other.data["gcode_state"]="IDLE"
        head=dict(device="dual",entry=1,record=None)
        self.client=self.make_client()
        self.assertEqual(self.post(self.prepare,head|{"record":1}).status_code,409)
        plan=self.post(self.prepare,head).json()
        self.assertTrue(plan["token"])
        sent=self.post(self.start,cleared_body(self.post, plan["token"], [0, 255]))
        self.assertEqual(sent.json()["queue"]["items"],[])
        self.assertRaises(QueueConflict,restored.queued_upload,"dual",1)
        self.internal.assert_called_once()
        cmd=json.loads(self.other.client.publish.call_args.args[1])["print"]
        self.assertEqual(cmd["url"],"file:///userdata/model/history/new.gcode.3mf")
        self.assertEqual(cmd["ams_mapping2"][2],{"ams_id":255,"slot_id":0})

    def test_remove_deletes_only_its_file_and_reorder_preserves_contents(self):
        for revision in range(2):
            self.assertEqual(self.post(self.queue,self.document()|{"revision":revision}).status_code,200)
        self.post(self.queue,dict(device="test",entry=2,revision=2,position=0))
        with self.history.db as db:
            db.execute("UPDATE queued_uploads SET sha='corrupt' WHERE entry=2")
        self.assertEqual(self.post(self.prepare,dict(device="test",record=None,entry=2)).status_code,409)
        self.post(self.queue,dict(device="test",revision=3,entry=2))
        self.assertRaises(QueueConflict,self.history.queued_upload,"test",2)
        self.assertEqual(self.history.queued_upload("test",1).info["plate"],2)

    def test_photo_confirm_only_one_send_temporary_file_erased(self):
        key=self.upload(jpeg(),"photo").json()["upload"]
        self.assertEqual(len(self.ipp.call_args.args),2)
        req=dict(device="photo",upload=key,confirmed=True)
        self.assertEqual(self.post(self.photo_start, req | {"confirmed": False}).status_code,400)
        self.assertEqual(self.post(self.prepare,dict(device="test",upload=key,plate=2)).status_code,409)
        result=self.post(self.photo_start,req)
        self.assertEqual(result.json(),dict(status="accepted",job=8))
        self.assertEqual(self.post(self.photo_start,req).status_code,409)
        self.assertEqual([len(c.args) for c in self.ipp.call_args_list],[2,2,3])
        self.assertFalse(Path(self.ipp.call_args.args[-1]).exists())

    def test_photo_validates_format_paper_identity_and_fresh_state(self):
        for wrong in [jpeg(1800,1200),jpeg(900,900),jpeg()+b"tail",sliced(),b"\xff\xd8\xff\xd9"]:
            self.assertEqual(self.upload(wrong,"photo").status_code,400)
        self.ipp.assert_not_called()
        for change in (dict(media="oe_photo_3x3in"),dict(ribbon=0),dict(accepting=False),dict(errors=["empty"])):
            before=self.state.copy()
            key=self.upload(jpeg(),"photo").json()["upload"]
            self.state.update(change)
            self.assertEqual(self.post(self.photo_start,dict(device="photo",upload=key,confirmed=True)).status_code,409)
            self.state.update(before)
        self.photo.ipp_uuid=None
        self.assertEqual(self.upload(jpeg(),"photo").status_code,409)
        self.assertTrue(all(len(c.args)==2 for c in self.ipp.call_args_list))

    def test_photo_uncertain_does_not_replay(self):
        key=self.upload(jpeg(),"photo").json()["upload"]
        self.ipp.side_effect=[[],TimeoutError]
        req=dict(device="photo",upload=key,confirmed=True)
        self.assertEqual(self.post(self.photo_start,req).json(),dict(status="uncertain"))
        self.assertEqual(self.post(self.photo_start,req).status_code,409)
        self.assertEqual(self.ipp.call_count,3)

    def test_nozzle_mismatch_and_failed_internal_verification_block_publish(self):
        doc = self.document(True)
        self.other.data["device"]["nozzle"]["info"][0]["diameter"] = 0.2
        plan = self.post(self.prepare, doc).json()
        self.assertIsNone(plan["token"])
        self.assertIn("喷嘴 1", " ".join(plan["reasons"]))
        self.other.data["device"]["nozzle"]["info"][0]["diameter"] = 0.4
        plan = self.post(self.prepare, doc).json()
        self.internal.side_effect = jobs.TransferError("verify", "mismatch")
        body = cleared_body(self.post, plan["token"], [0, 255])
        result = self.post(self.start, body)
        self.assertEqual(result.status_code, 502)
        data = result.json()
        self.assertEqual((data["code"], data["stage"], data["reason"]),
                         ("transfer_failed", "verify", "mismatch"))
        self.assertIs(data["sent"], False)
        self.assertIn("未发送开印指令", data["detail"])
        self.assertGreater(self.internal.call_args.kwargs["deadline"], time.monotonic())
        self.other.client.publish.assert_not_called()

    def test_select_one_of_two_complete_plates(self):
        contents = sliced()
        with zipfile.ZipFile(io.BytesIO(contents)) as z:
            xml = z.read("Metadata/slice_info.config").decode()
            selected = xml[xml.rindex("<plate>"):xml.rindex("</plate>")+8]
            xml = xml.replace('<plate><metadata key="index" value="1"/></plate>',
                              selected.replace('key="index" value="2"', 'key="index" value="1"'))
            extra = {"Metadata/slice_info.config": xml,
                     "Metadata/plate_1.gcode": z.read("Metadata/plate_2.gcode"),
                     "Metadata/plate_1.gcode.md5": z.read("Metadata/plate_2.gcode.md5")}
        info = self.upload(sliced(extra=extra)).json()
        self.assertEqual(info["plates"], [1, 2])
        request = dict(device="test", upload=info["upload"])
        self.assertEqual(self.post(self.prepare, request).status_code, 400)
        tokens = []
        for plate in info["plates"]:
            plan = self.post(self.prepare, request | {"plate":plate}).json()
            tokens.append(cleared_body(self.post, plan["token"], [0, 2]))
            self.assertEqual(plan["plate"], plate)
            self.assertTrue(plan["token"])
        first = tokens[0]
        self.assertEqual(self.post(self.start, first).status_code, 409)
        self.ftps.assert_not_called()

    def test_reuse_verified_copy_only_after_exact_device_report(self):
        doc = self.document()
        def transferred(p, obj, *, deadline):
            return jobs.copy_name(obj)
        self.ftps.side_effect = transferred
        plan = self.post(self.prepare, doc).json()
        result = self.post(self.start, cleared_body(self.post, plan["token"], [0, 2]))
        self.assertEqual(result.status_code, 202, result.text)
        task = json.loads(self.p.client.publish.call_args.args[1])["print"]["subtask_name"]
        self.assertIsNone(self.p.job.archive)
        self.p.data.update(subtask_name=task, gcode_file="Metadata/plate_2.gcode")
        self.p.job.observe(self.p, dict(online=True, task=task, state="RUNNING"))
        self.assertEqual(self.p.job.archive.info["filename"], task + ".gcode.3mf")
        self.assertIsNone(self.p.job.submitted)
        self.p.job_generation += 1
        self.p.job.observe(self.p, dict(online=True, task=task, state="RUNNING"))
        self.assertIsNone(self.p.job.archive)


class Transport(unittest.TestCase):
    def client(self, initial=1, offset=0, final=0, allow=True):
        sock = Mock()
        internal = jobs.Internal(Mock(), sock)
        replies = [
            dict(sequence=1,cmdtype=7,result=0,reply=dict(upload_storage=["emmc"],
                allow_internal_model_download=allow)),
            dict(sequence=3,cmdtype=5,result=initial,reply=dict(chunk_size=1,offset=offset)),
            dict(sequence=3,cmdtype=5,result=final)]
        internal.receive = Mock(side_effect=[json.dumps(frame).encode() for frame in replies])
        return internal

    def test_chunk_pipeline_and_terminal_digest(self):
        internal = self.client()
        payload = b"abc" * 900
        internal.upload("test.gcode.3mf", payload)
        writes = [c.args[0] for c in internal.sock.sendall.call_args_list]
        self.assertEqual(len(writes), 10)
        self.assertEqual(internal.receive.call_count, 3)
        self.assertEqual(json.loads(writes[3])["req"], dict(type="model", storage="emmc",
            path="test.gcode.3mf",total=len(payload)))
        for index in range(3):
            frame, body = writes[4+2*index:6+2*index]
            self.assertEqual(struct.unpack("<4I",frame)[0],len(body))
            header, payload_part = body.split(b"\n\n",1)
            data = json.loads(header)
            self.assertEqual(data["sequence"],3)
            self.assertEqual(data["cmdtype"],5)
            offset = index * 1024
            self.assertEqual(payload_part,payload[offset:offset+1024])
            params = dict(frag_id=index,offset=offset,size=len(payload_part))
            if index==2:
                params["file_md5"]=hashlib.md5(payload).hexdigest()
            self.assertEqual(data["req"],params)

    def test_no_overwrite_or_resume_and_no_unverifiable_target(self):
        for opts in (dict(initial=19),dict(offset=1),dict(allow=False)):
            internal = self.client(**opts)
            self.assertRaises(ValueError,internal.upload,"new.gcode.3mf",b"fake")
            self.assertLessEqual(internal.sock.sendall.call_count,4)
        self.assertRaises(ValueError,self.client(final=2).upload,"new.gcode.3mf",b"fake")
        self.assertRaises(ValueError,self.client().upload,"../a.gcode.3mf",b"fake")

    @patch("jobs.Connection")
    @patch("jobs.Internal")
    def test_downloaded_3mf_must_match(self, client, connection):
        p = fake_printer("X2D")
        p.code="mock"
        obj = archive(dual=True)
        client.return_value.download.return_value=io.BytesIO(b"different")
        self.assertRaises(ValueError,jobs.upload_internal,p,obj)
        client.return_value.download.return_value=io.BytesIO(obj.buf.getvalue())
        name=jobs.upload_internal(p,obj)
        self.assertRegex(name, r"^Fixture-R[0-9a-f]{12}-[0-9a-f]{8}\.gcode\.3mf$")
        self.assertEqual(client.return_value.download.call_args.args,(name,))
        self.assertEqual(client.return_value.upload.call_args.args[0],name)
        with self.assertRaises(ValueError):
            _ = client.return_value.upload.call_args.args[1].nbytes

    @patch("photo_print.subprocess.run")
    def test_ipptool_fixed_program_and_response(self, run):
        run.return_value=Mock(returncode=0,stdout=plistlib.dumps(dict(Successful=True,Tests=[
            dict(StatusCode="successful-ok",ResponseAttributes=[{"job-id": 91}])
        ])))
        paper="na_index-4x6_4x6in"
        photo_print.ipp("192.0.2.1",paper)
        self.assertIn(b"Validate-Job",run.call_args.kwargs["input"])
        self.assertNotIn(b"FILE",run.call_args.kwargs["input"])
        self.assertEqual(photo_print.ipp("192.0.2.1",paper,"/tmp/example.jpg"),[{"job-id":91}])
        self.assertEqual(run.call_args.kwargs["input"].count(b"Print-Job"),1)
        self.assertIn(b"FILE $filename",run.call_args.kwargs["input"])
        self.assertRaises(ValueError,photo_print.ipp,"192.0.2.1","invalid")
        self.assertEqual(run.call_count,2)
