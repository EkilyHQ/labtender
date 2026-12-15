"""Platform-independent Windows driver, installer and network boundary tests."""
import io
import ipaddress
import os
import struct
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import admin
import cnc
import ipp_client as ipp
import mesh
import lan_discovery as lan
import photo
import photo_print
import windows_host
from deploy.windows.tailnet import unpack
from device_templates import BUILTINS


def reply(number, attributes, code=0):
    return struct.pack(">BBHI", 1, 1, code, number) + b"\x01" + attributes + b"\x03"


def integer(value):
    return struct.pack(">i", value)


class IppTests(unittest.TestCase):
    def setUp(self):
        self.uid = "79cb26a5-71cd-4ab9-a01e-7ccba0d06912"
        self.paper = "na_index-4x6_4x6in"
        self.host = "192.168.78.7"
        self.device = photo.Photo(dict(id="photo", host=self.host, name="彩印", ipp_uuid=self.uid))
        self.attrs = b"".join((
            b"\x04", ipp.attr(0x41,"printer-device-id","MFG:Princiao;MDL:Smart 2 Pro;"),
            ipp.attr(0x45, "printer-uuid","urn:uuid:" + self.uid),
            ipp.attr(0x23, "printer-state",integer(3)),
            ipp.attr(0x44, "printer-state-reasons","none"),
            ipp.attr(0x22, "printer-is-accepting-jobs", b"\x01"),
            ipp.attr(0x44, "marker-types","ink-ribbon"), ipp.attr(0x21, "marker-levels", integer(63)),
            ipp.attr(0x44, "media-ready",self.paper),
            ipp.attr(0x32, "printer-resolution-default",struct.pack(">iiB",300,300,3)),
            ipp.attr(0x49, "document-format-supported",("image/urf","image/jpeg")),
        ))
        self.requests = []
        def answer():
            body = conn.request.call_args.args[2]
            self.assertEqual(conn.request.call_args.args[:2],("POST", "/ipp/print"))
            operation, number = struct.unpack_from(">HI",body,2)
            self.requests.append(operation)
            response = {
                11:self.attrs,
                10:b"\x02"+ipp.attr(0x21,"job-id",integer(5))+ipp.attr(0x23,"job-state",integer(9)),
                4:b"",
                2:b"\x02"+ipp.attr(0x21,"job-id",integer(6))
            }[operation]
            stream = io.BytesIO(reply(number, response))
            stream.status = 200
            stream.headers = Message()
            stream.headers["Content-Type"]="application/ipp"
            return stream

        conn = self.enterContext(patch("ipp_client.http.client.HTTPConnection")).return_value
        self.conn = conn
        conn.getresponse.side_effect = answer
        # Replace module-specific OS references; the test runner stays on its own platform.
        for module in ("photo", "photo_print"):
            self.enterContext(patch(module+".os", SimpleNamespace(name="nt")))

    def test_poll_jobs_preflight_and_exactly_one_print(self):
        values, uid, _ = self.device.read_status()
        self.assertEqual((values["state"],values["ribbon"],values["resolution"],uid),
                         ("IDLE",63,"300dpi",self.uid))
        queued = photo.query_jobs(self.host)
        self.assertEqual([j["state"] for j in queued],["FINISH"])
        doc = SimpleNamespace(printer=self.device,media=self.paper,data=b"mock jpeg",
                             identity=(self.device.host,uid,"彩印"))
        self.assertEqual(photo_print.start(doc),{"status":"accepted","job":6})
        self.assertEqual(self.requests,[11,10,10,11,4,2])
        self.assertTrue(self.conn.request.call_args.args[2].endswith(b"\x03mock jpeg"))

    def test_wrong_identity_ignored_and_no_replay_on_lost_response(self):
        self.attrs = self.attrs.replace(self.uid.encode(), ("00"+self.uid[2:]).encode())
        with self.assertRaises(ValueError):
            self.device.read_status()
        self.assertEqual(self.requests,[11])
        with patch("photo_print.preflight"):
            self.conn.getresponse.side_effect = TimeoutError
            doc = SimpleNamespace(printer=self.device,media=self.paper,data=b"mock jpeg",
                                 identity=(self.device.host,self.uid,"彩印"))
            self.assertEqual(photo_print.start(doc),{"status":"uncertain"})
            self.assertEqual(self.conn.request.call_count,2)

    def test_truncated_ambiguous_and_stale_ids_fail_closed(self):
        rep = reply(56,self.attrs)
        extra = ipp.attr(0x45,"printer-uuid",self.uid)
        for broken in (rep[:-1],rep[:13],rep+b"\x03",reply(8,self.attrs),
                       reply(56,self.attrs+extra),reply(56,self.attrs,0x0400),
                       reply(56,self.attrs,1),rep+b"\0"*ipp.MAX_REPLY):
            with self.assertRaises(ValueError):
                ipp.parse(broken,56,4,ipp.PRINTER,strict=True)


class HostTests(unittest.TestCase):
    def test_windows_has_all_templates_and_driver_types(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            cfg = windows_host.load(home,admin.persist)
            app = admin.management(cfg,[],home,8081,dashboard_access=lambda r: True)
            with TestClient(app) as client:
                info = client.get("/manage/devices").json()
                self.assertTrue(info["windows"])
                self.assertEqual(set(t["id"] for t in info["templates"]),set(BUILTINS))
                self.assertEqual(set(t["id"] for t in info["profiles"]),set(admin.DRIVERS))
                headers = {"Origin":"http://testserver", "X-Labtender":"manage"}
                for key, spec in BUILTINS.items():
                    result=client.post("/manage/templates/preview",headers=headers,
                              json={"definition":spec,"version":info["version"]})
                    self.assertEqual(result.status_code, 200, result.text)
                snapshot = dict(scanning=False, devices=[], unavailable=[])
                with patch("lan_discovery.Nearby.search", return_value=snapshot) as discover:
                    self.assertEqual(client.post("/manage/discover",headers=headers,
                                      json={"refresh": True}).json(),snapshot)
                    self.assertEqual(discover.call_args.args[1], BUILTINS)
                    self.assertTrue(discover.call_args.args[2])
                for payload, status in ((b"{", 400), (b"[]", 400), (b"x" * 4097, 413)):
                    res = client.post("/manage/discover",
                                      headers=headers | {"Content-Type": "application/json"},
                                      content=payload)
                    self.assertEqual(res.status_code, status)
                self.assertFalse(mesh.permitted("POST","/manage/discover"))
                self.assertEqual(client.post("/manage/discover",json={}).status_code,403)
                self.assertEqual(client.get("/manage/devices").json()["devices"],[])

    def test_discovery_uses_template_protocol_and_excludes_known_or_ambiguous(self):
        rows = [("Wi-Fi",ipaddress.ip_network("192.168.78.0/24"),"192.168.78.1")]
        discovered = [("192.168.78."+str(i),s) for i,s in enumerate(
            ["ABC12345","DUPLICATE","DUPLICATE","XYZ98765"],2)]
        cfg={"devices":[{"serial":"ABC12345","host":"192.168.78.9"}],
             "lan":str(rows[0][1]),"interface":rows[0][0]}
        with patch("windows_host.networks",return_value=rows):
            self.assertEqual(lan.local_interfaces(cfg), rows)
            for driver in ("bambu", "udp-status", "ipp"):
                notices = [lan.Notice(ip,driver,identity,identity,layouts=("makera-cnc",))
                           for ip,identity in discovered]
                hints = lan.suggestions(notices, BUILTINS, cfg["devices"])
                self.assertEqual([h["host"] for h in hints], ["192.168.78.5"])
                self.assertEqual(hints[0].get("serial"), "XYZ98765" if driver=="bambu" else None)
                self.assertEqual(hints[0]["name"], "XYZ98765")
                self.assertEqual(hints[0]["templates"], ["makera-cnc"] if driver=="udp-status" else [])
        self.assertIsNone(cnc.parse_status(b"x,192.168.78.8,2222,b,Ready","192.168.78.5",
                                              BUILTINS["makera-cnc"]["options"]))

    def test_reader_cache_whitelists_fields_and_expires(self):
        self.assertEqual(unpack('{"BackendState":"NeedsLogin","AuthURL":"private"}'),
                         {"BackendState":"NeedsLogin"})
        data = unpack('''{"BackendState":"Running", "User":{"1":{"LoginName":"private"}},
            "Self":{"ID":"local","UserID":1,"PrivateKey":"private"},
            "Peer":{"x":{"ID":"pc","UserID":2,"Online":true,"TailscaleIPs":["100.82.0.1"],
                         "Endpoints":["private"]},"y":{"Online":false,"ID":"hidden"}}}''')
        self.assertNotIn("private",str(data))
        self.assertEqual([p["ID"] for p in data["Peer"].values()],["pc"])
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"status.json"
            self.assertEqual(mesh.cached_status(path),{})
            path.write_bytes(b'{"BackendState":"Stopped"}')
            self.assertEqual(mesh.cached_status(path),{"BackendState":"Stopped"})
            old = time.time()-20
            os.utime(path,(old,old))
            self.assertEqual(mesh.cached_status(path),{})
            path.write_bytes(b"partial")
            self.assertEqual(mesh.cached_status(path),{})
