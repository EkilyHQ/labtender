import json
import os
import time
import unittest
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["LABTENDER_DEMO"] = "1"
import app
from printers import Printer, normalize
from fastapi.testclient import TestClient


class Tests(unittest.TestCase):
    def test_access(self):
        status = dict(
            Self=dict(UserID=1),
            BackendState="Running",
            Peer={
                "a": dict(UserID=1, TailscaleIPs=["100.64.0.2"]),
                "b": dict(UserID=2, TailscaleIPs=["100.64.0.3"]),
                "c": dict(UserID=1, Tags=["tag:shared"], TailscaleIPs=["100.64.0.4"]),
            },
        )
        with patch.object(app, "peers", app.own_peers(status)), patch.object(
            app, "local", {"100.64.0.1": "tailscale0", "192.168.1.2": "eth0"}
        ), patch.object(app, "config", dict(lan="192.168.1.0/24", interface="eth0")):
            self.assertTrue(app.allowed("192.168.1.5", "192.168.1.2"))
            self.assertTrue(app.allowed("100.64.0.2", "100.64.0.1"))
            for src in ["100.64.0.3", "100.64.0.4", "203.0.113.2"]:
                for dst in app.local:
                    self.assertFalse(app.allowed(src, dst))

    def test_missing_and_error(self):
        d = normalize(
            dict(
                gcode_state="FAILED",
                print_error=32,
                ams={"ams": [{"id": "0", "tray": [{"id": "1", "remain": -1}]}]},
            )
        )
        self.assertIsNone(d["materials"][0]["type"])
        self.assertIsNone(d["materials"][0]["remaining"])
        self.assertEqual(len(d["errors"]), 2)
        self.assertEqual(d["temperatures"], {})

    def test_chamber(self):
        data = {"device": {"ctc": {"info": {"temp": 32}}}}
        self.assertNotIn("chamber", normalize(data, "A1")["temperatures"])
        self.assertEqual(normalize(data, "X2D")["temperatures"]["chamber"], [32, None])

    def test_mqtt(self):
        p = Printer.__new__(Printer)
        p.client = Mock(serial="fake")
        p.info = dict(id="a")
        p.model = "A1"
        p.updated = 0
        p.lock = Lock()
        p.subscribed(p.client, None, 0, [], None)

        def report(**changes):
            p.receive(
                None, None, SimpleNamespace(payload=json.dumps({"print": changes}))
            )

        report(
            gcode_state="RUNNING",
            mc_percent=3,
            ams={"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA"}]}]},
        )
        report(mc_percent=4, ams={"tray_now": "0"})
        self.assertTrue(p.snapshot()["materials"][0]["active"])
        self.assertEqual(p.snapshot()["progress"], 4)
        p.updated = time.time() - 50
        self.assertFalse(p.snapshot()["online"])
        self.assertIsNone(p.snapshot()["progress"])
        p.disconnect()
        self.assertEqual(p.snapshot()["connection"], "offline")
        p.subscribed(p.client, None, 0, [], None)
        report(gcode_state="IDLE")
        self.assertTrue(p.snapshot()["online"])
        self.assertFalse(p.snapshot()["materials"])
        for call in p.client.publish.call_args_list:
            self.assertEqual(
                json.loads(call.args[1]),
                dict(pushing=dict(sequence_id="0", command="pushall")),
            )

    def test_api(self):
        with TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as c:
            for endpoint in ["overview", "devices", "devices/a1", "system"]:
                self.assertEqual(c.get("/api/v1/" + endpoint).status_code, 200)
            self.assertEqual(c.get("/api/v1/devices/absent").status_code, 404)
            self.assertEqual(
                c.get("/healthz", headers={"host": "invalid.example"}).status_code, 403
            )
            self.assertEqual(c.post("/api/v1/devices/a1").status_code, 405)
