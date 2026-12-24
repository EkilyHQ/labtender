import json
import time
import unittest
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
from admin import management
from printers import Printer, normalize
from telemetry import prompt_sound


class PrinterSwitchTests(unittest.TestCase):
    def setUp(self):
        p = self.printer = Printer.__new__(Printer)
        p.info = {"id": "sample"}
        p.client = Mock(serial="EXAMPLE", verified=True)
        p.client.publish.return_value.rc = 0
        p.lock = Lock()
        p.switch_next = {}
        p.connected = True
        p.updated = p.state_updated = time.time()
        p.updated_tick = p.state_tick = time.monotonic()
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

    def test_prompt_sound_report_precedence(self):
        for home, state in [(0, None), (1 << 17, None), (1 << 18, False),
                            (3 << 17, True), (-1, True), ("262144", None)]:
            readings = normalize({"home_flag": home})["readings"]
            self.assertIs(readings.get("promptSound"), state)
            self.assertNotIn("home_flag", readings)
        # A second-generation report can explicitly withdraw legacy support.
        data = dict(home_flag=3 << 17, fun="0", cfg="400000")
        self.assertIsNone(prompt_sound(data))
        data.update(fun="100")
        self.assertTrue(prompt_sound(data))
        data.update(cfg="000000")
        self.assertIs(prompt_sound(data), False)
        self.assertIsNone(prompt_sound(data | {"support_prompt_sound": False}))
        self.assertTrue(prompt_sound(dict(cfg="400000", support_prompt_sound=True)))
        for invalid in (True, None, "ZZZ", "", -1, "1" * 17):
            self.assertIsNone(prompt_sound(data | dict(cfg=invalid)))
            self.assertIsNone(prompt_sound(data | dict(fun=invalid)))
        self.assertIsNone(prompt_sound({"fun": "100"}))
        self.assertIsNone(prompt_sound({"sound_enable": True}))

    def test_sound_guard_and_status_confirmation(self):
        p = self.printer
        self.assertFalse(p.set_prompt_sound(True))
        p.data.update(home_flag=1 << 18)
        p.connected = False
        self.assertFalse(p.set_prompt_sound(True))
        p.connected = True
        p.client.verified = False
        self.assertFalse(p.set_prompt_sound(True))
        p.client.verified = True
        p.updated -= 60
        self.assertFalse(p.set_prompt_sound(True))
        p.updated = time.time()
        url = "http://127.0.0.1:8081"
        headers = {"origin": url, "x-labtender": "manage"}
        app = management({"devices": [], "lan": "192.168.1.0/24"}, [p], None, 8081)
        body = dict(id="sample", on=True)
        with TestClient(app, base_url=url, client=("127.0.0.1", 3000)) as client:
            def post(data):
                return client.post("/manage/sound", json=data, headers=headers).status_code
            self.assertEqual(client.post("/manage/sound", json=body).status_code, 403)
            self.assertEqual(post(body | {"command": "other"}), 400)
            self.assertEqual(post(body | {"on": 1}), 400)
            self.assertEqual(post(body | {"id": "other"}), 404)
            self.assertEqual(post(body | {"on": False}), 409)
            p.client.publish.assert_not_called()
            self.assertEqual(post(body), 202)
            self.assertEqual(post(body), 409)
            self.assertIs(prompt_sound(p.data), False)
            p.client.publish.assert_called_once()
            call = p.client.publish.call_args
            self.assertEqual(call.args[0], "device/EXAMPLE/request")
            self.assertFalse(call.kwargs["retain"])
            payload = json.loads(call.args[1])
            self.assertTrue(payload["print"].pop("sequence_id").isdigit())
            self.assertEqual(payload, {"print": {"command": "print_option", "sound_enable": True}})
            self.assertTrue(p.set_chamber_light(False))
            p.data.update(home_flag=3 << 17)
            p.switch_next.clear()
            self.assertEqual(post(body | {"on": False}), 202)
            self.assertIs(json.loads(p.client.publish.call_args.args[1])["print"]["sound_enable"], False)

    def test_incremental_sound_report_reconnect_and_command_echo(self):
        p = self.printer
        p.model = "A1"
        p.subscribed(p.client, None, 0, [], None)

        def report(**fields):
            p.receive(None, None, SimpleNamespace(payload=json.dumps({"print": fields})))

        report(gcode_state="RUNNING", home_flag=1 << 18)
        self.assertIs(p.snapshot()["readings"]["promptSound"], False)
        self.assertTrue(p.set_prompt_sound(True))
        report(command="print_option", sound_enable=True, home_flag=3 << 17, result="ok")
        self.assertIs(p.snapshot()["readings"]["promptSound"], False)
        report(command="push_status", home_flag=3 << 17)
        self.assertIs(p.snapshot()["readings"]["promptSound"], True)
        report(mc_percent=70)
        self.assertIs(p.snapshot()["readings"]["promptSound"], True)
        p.disconnect()
        self.assertNotIn("promptSound", p.snapshot()["readings"])
        p.subscribed(p.client, None, 0, [], None)
        report(gcode_state="RUNNING")
        self.assertNotIn("promptSound", p.snapshot()["readings"])
        self.assertFalse(p.set_prompt_sound(False))
        messages = [json.loads(call.args[1]) for call in p.client.publish.call_args_list]
        self.assertEqual(sum("print" in message for message in messages), 1)
