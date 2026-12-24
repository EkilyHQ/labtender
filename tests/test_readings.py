import os
import json
import unittest
from threading import Lock
from unittest.mock import patch
from types import SimpleNamespace
from fastapi.testclient import TestClient
from printers import normalize, Printer
from materials import Inventory, Reports


class ReadingsTests(unittest.TestCase):
    def test_external_not_automatically_added(self):
        data = dict(vir_slot=[{}, dict(tray_type="PLA", tray_color="AA00BBFF")])
        reports = Reports()

        def send(model):
            items = normalize(data, model)["materials"]
            self.assertEqual(items[0]["label"], "外置 2")
            reports.update("sample", data, data, items, 42, model=model)
            return reports.drain(True)

        old, _ = send("A1")
        self.assertEqual(len(old), 1)
        self.assertEqual(send("X2D"), ([], {}))
        inv = Inventory(None)
        inv.rows["prior"] = old[0] | dict(model="X2D")
        self.assertFalse(inv.response()["items"])
        self.assertIn("prior", inv.rows)
        inv.rows["prior"].update(identified=True, remainingAt=41, remaining=31)
        self.assertEqual(inv.response()["items"][0]["remaining"], 31)

    def test_model_capabilities(self):
        report = dict(
            gcode_state="RUNNING",
            spd_lvl=2,
            spd_mag=100,
            stg_cur=0,
            mc_print_sub_stage=1,
            ams_status=768,
            wifi_signal="-48dBm",
            cooling_fan_speed="8",
            big_fan1_speed="12",
            heatbreak_fan_speed="99",
            hms=[],
            ipcam=dict(ipcam_record="enable", timelapse="disable", url="secret"),
            upgrade_state=dict(status="IDLE", sn="secret"),
            ams=dict(
                ams=[dict(id="0", humidity="5", temp="0.0")], tray_reading_bits="1"
            ),
        )
        a = normalize(report, "A1")["readings"]
        self.assertEqual(a["speed"], {"mode": "标准", "percent": 100})
        self.assertEqual(a["fanLevels"], {"part": 8})
        self.assertEqual(a["amsEnvironment"], [])
        self.assertEqual(a["wifiDbm"], -48)
        self.assertEqual(a["rfid"], "读取中")
        self.assertNotIn("changeStep", a)
        self.assertTrue(a["printerRecording"])
        self.assertNotIn("secret", json.dumps(a))
        report.update(
            stg_cur=4,
            ams_status=256,
            device={
                "nozzle": {
                    "info": [dict(id=i, type="HS01", diameter=0.4) for i in [0, 1]]
                },
                "extruder": {"info": [dict(id=1, temp=(210 << 16) + 209)]},
            },
        )
        report["ams"]["ams"][0].update(temp="31.2", humidity_raw="36")
        x = normalize(report, "X2D")["readings"]
        self.assertTrue(x["nozzles"][1]["heatingEnabled"])
        self.assertEqual(x["nozzles"][0]["material"], "硬化钢")
        self.assertEqual(x["changeStep"], 1)
        self.assertEqual(x["amsEnvironment"][0]["humidity"], 36)
        self.assertEqual(x["fanLevels"]["aux"], 12)
        self.assertNotIn(
            "speed", normalize(report | dict(gcode_state="IDLE"), "X2D")["readings"]
        )

    def test_webkit_media_negotiation(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app

        printer = Printer.__new__(Printer)
        printer.info = {"id": "example"}
        printer.start = printer.stop = lambda: None

        async def stream(valid):
            yield b"--frame"

        printer.camera = SimpleNamespace(live=stream)
        with patch.object(app, "healthy", return_value=True), TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 1)
        ) as client:
            with patch.object(app, "printers", [printer]), patch.object(
                app, "healthy", return_value=True
            ):
                import time

                printer.connected = True
                printer.lock = Lock()
                printer.client = SimpleNamespace(verified=True)
                printer.updated = printer.state_updated = time.time()
                printer.updated_tick = printer.state_tick = time.monotonic()
                for model, accept, expected in [
                    ("A1", "*/*", "multipart/x-mixed-replace"),
                    ("A1", "application/octet-stream", "application/octet-stream"),
                    ("X2D", "application/octet-stream", "video/mp4"),
                ]:
                    printer.model = model
                    response = client.get(
                        "/api/v1/devices/example/live", headers={"Accept": accept}
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(
                        response.headers["content-type"].startswith(expected)
                    )
                    self.assertEqual(response.content, b"--frame")
