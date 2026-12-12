import json
import time
import unittest
from threading import Lock
from unittest.mock import Mock

from fastapi.testclient import TestClient
from admin import management
from printers import Printer


class LightTests(unittest.TestCase):
    def setUp(self):
        p = self.printer = Printer.__new__(Printer)
        p.info = {"id": "sample"}
        p.client = Mock(serial="EXAMPLE", verified=True)
        p.client.publish.return_value.rc = 0
        p.lock = Lock()
        p.connected = True
        p.updated = time.time()
        p.data = {"gcode_state": "RUNNING",
                  "lights_report": [{"node": "chamber_light", "mode": "on"}]}

    def test_no_publish_when_unknown_unverified_or_stale(self):
        p = self.printer
        p.client.verified = False
        self.assertFalse(p.set_chamber_light(False))
        p.client.verified = True
        p.connected = False
        self.assertFalse(p.set_chamber_light(False))
        p.connected = True
        p.updated -= 60
        self.assertFalse(p.set_chamber_light(False))
        p.updated = time.time()
        for report in [[], [{"node": "work_light", "mode": "on"}],
                       [{"node": "chamber_light", "mode": "flashing"}]]:
            p.data["lights_report"] = report
            self.assertFalse(p.set_chamber_light(False))
        p.client.publish.assert_not_called()

    def test_switch_only_and_no_optimistic_state(self):
        p = self.printer
        app = management({"devices": [], "lan": "192.168.1.0/24"}, [p], None, 8081)
        url = "http://127.0.0.1:8081"
        headers = {"origin": url, "x-labtender": "manage"}
        body = {"id": "sample", "on": False}
        with TestClient(app, base_url=url, client=("127.0.0.1", 3000)) as client:
            def post(data):
                return client.post("/manage/light", json=data, headers=headers).status_code

            self.assertEqual(client.post("/manage/light", json=body).status_code, 403)
            self.assertEqual(post(body | {"command": "other"}), 400)
            self.assertEqual(post(body | {"on": 0}), 400)
            self.assertEqual(post(body | {"id": "other"}), 404)
            self.assertEqual(post(body | {"on": True}), 409)
            p.client.publish.assert_not_called()
            self.assertEqual(post(body), 202)
            self.assertEqual(post(body), 409)
            self.assertEqual(p.data["lights_report"][0]["mode"], "on")
            p.client.publish.assert_called_once()
            call = p.client.publish.call_args
            self.assertEqual(call.args[0], "device/EXAMPLE/request")
            self.assertFalse(call.kwargs["retain"])
            payload = json.loads(call.args[1])
            self.assertEqual(set(payload), {"system"})
            system = payload["system"]
            self.assertEqual(system["command"], "ledctrl")
            self.assertEqual(system["led_node"], "chamber_light")
            self.assertEqual(system["led_mode"], "off")
