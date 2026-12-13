import json
import time
from types import SimpleNamespace
from fastapi.testclient import TestClient
from admin import management
from test_reprint import fake_printer
import unittest


class SpeedTests(unittest.TestCase):
    def setUp(self):
        p = self.p = fake_printer()
        p.data.update(gcode_state="RUNNING", subtask_name="demo", spd_lvl=2)
        p.switch_next = {}
        p.job = SimpleNamespace(token="job", identity=("demo", 1, p.job_generation, None))
        app = management({"devices": [], "lan": "192.168.1.0/24"}, [p], None, 8081)
        self.url = "http://127.0.0.1:8081"
        self.client = self.enterContext(TestClient(app, base_url=self.url, client=("127.0.0.1", 3010)))
        self.body = dict(id="test", jobId="job", level=3, previous=2)

    def post(self, **kwargs):
        return self.client.post("/manage/speed", json=self.body | kwargs,
                                headers={"origin": self.url, "x-labtender": "manage"}).status_code

    def test_fixed_payload_and_wait_for_telemetry(self):
        self.assertEqual(self.client.post("/manage/speed", json=self.body).status_code, 403)
        for value in (False, True, -1, 0, 5, "3", 1.5, None, {}):
            self.assertEqual(self.post(level=value), 400)
        self.assertEqual(self.post(command="other"), 400)
        self.assertEqual(self.post(previous=1), 409)
        self.assertEqual(self.post(jobId="different"), 409)
        self.assertEqual(self.post(level=2), 409)
        self.p.client.publish.assert_not_called()
        self.assertEqual(self.post(), 202)
        self.assertEqual(self.post(), 409)
        self.p.client.publish.assert_called_once()
        call = self.p.client.publish.call_args
        self.assertEqual(call.args[0], "device/SERIAL/request")
        self.assertEqual(call.kwargs, dict(qos=0, retain=False))
        payload = json.loads(call.args[1])
        self.assertTrue(payload["print"].pop("sequence_id").isdigit())
        self.assertEqual(payload, {"print": {"command": "print_speed", "param": "3"}})
        self.assertEqual(self.p.data["spd_lvl"], 2)

    def test_stale_task_or_inactive_machine_never_publishes(self):
        p = self.p
        for state in ("PAUSE", "PREPARE", "IDLE", "FINISH"):
            p.data["gcode_state"] = state
            self.assertEqual(self.post(), 409)
        p.data.update(gcode_state="RUNNING", subtask_name="auto_cali_for_user_param.gcode")
        p.job.identity = (p.data["subtask_name"], 1, p.job_generation, None)
        self.assertEqual(self.post(), 409)
        p.data.update(subtask_name="demo")
        p.job.identity = ("demo", 1, p.job_generation, None)
        p.state_updated -= 46
        self.assertEqual(self.post(), 409)
        p.state_updated = time.time()
        p.job_generation += 1
        self.assertEqual(self.post(), 409)
        p.client.publish.assert_not_called()
