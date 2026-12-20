import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from admin import management, persist
from camera import Camera
from cnc import CNC
from photo import parse
from printers import normalize


class Tests(unittest.TestCase):
    def test_filament(self):
        payload = {
            "ams": {
                "ams": [
                    {
                        "id": "0",
                        "tray": [
                            {"id": x, "tray_type": "PLA", "remain": 100}
                            for x in range(4)
                        ],
                    }
                ],
                "tray_exist_bits": "d",
                "tray_reading_bits": "4",
                "tray_is_bbl_bits": "f",
            }
        }
        for tray in normalize(payload, "A1")["materials"]:
            self.assertIsNone(tray["remaining"])
        trays = normalize(payload, "X2D")["materials"]
        self.assertEqual(trays[0]["remaining"], 100)
        self.assertEqual(trays[1]["status"], "empty")
        self.assertEqual(trays[2]["status"], "reading")
        self.assertEqual(
            normalize(
                {"device": {"extruder": {"info": [{"id": 1, "temp": 14418139}]}}}, "X2D"
            )["temperatures"]["tool1"],
            [219, 220],
        )

    def test_photo(self):
        values = parse(
            "printer-device-id (text) = MFG:Princiao;MDL:Smart 2 Pro;\nprinter-state (enum) = idle\nmarker-types (keyword) = ink-ribbon\nmarker-levels (integer) = 100"
        )
        self.assertEqual(values["ribbon"], 100)
        self.assertIsNone(values["queue"])
        with self.assertRaises(ValueError):
            parse("printer-device-id (text) = MFG:Other;")

    def test_broadcast(self):
        cnc = CNC(dict(id="cnc", host="192.168.1.104", name="Test"))
        for raw in (b"broken", b"Mill,192.168.1.103,1234,0,Idle", b"\xff"):
            cnc.accept(raw, cnc.host)
            self.assertFalse(cnc.snapshot()["online"])
        cnc.accept(b"Mill,192.168.1.104,1234,0,Idle", cnc.host)
        self.assertEqual(cnc.snapshot()["state"], "Idle")
        with patch("cnc.time.time", return_value=time.time() + 12):
            self.assertFalse(cnc.snapshot()["online"])
            self.assertIsNotNone(cnc.snapshot()["updated"])

    def test_cache(self):
        async def run():
            c = Camera(None)
            with patch("camera.read_frame", return_value=b"image") as capture:
                a, b = await asyncio.gather(c.get(), c.get())
                self.assertEqual(a, b)
                capture.assert_called_once()

        asyncio.run(run())

    def test_private(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            persist(path, {"devices": []})
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with patch("admin.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    persist(path, {"devices": [{}]})
            self.assertEqual(json.loads(path.read_text()), {"devices": []})

    def test_editor(self):
        cfg = {"devices": [], "lan": "192.168.1.0/24"}
        service = management(cfg, [], None, 8081, True)
        url = "http://127.0.0.1:8081"
        with TestClient(service, base_url=url, client=("127.0.0.1", 3000)) as c:

            def get():
                return c.get("/manage/devices").json()

            def action(a, **k):
                return c.post(
                    "/manage/" + a,
                    json={**k, "version": get()["version"]},
                    headers={"origin": url, "x-labtender": "manage"},
                )

            self.assertEqual(c.post("/manage/save", json={}).status_code, 403)
            self.assertEqual(
                c.get("/manage/devices", headers={"host": "other.invalid"}).status_code,
                403,
            )
            row = dict(
                name="Test",
                host="192.168.1.2",
                serial="TEST00001",
                code="12345678",
                model="A1",
            )
            self.assertEqual(action("save", **row).status_code, 200)
            d = get()["devices"][0]
            self.assertNotIn("code", d)
            self.assertEqual(
                action(
                    "save", **(d | {"name": "Updated", "host": "192.168.1.3"})
                ).status_code,
                200,
            )
            self.assertEqual(get()["devices"][0]["name"], "Updated")
            self.assertEqual(action("save", **d, code="00000000").status_code, 422)
            self.assertEqual(get()["devices"][0]["host"], "192.168.1.3")
            self.assertEqual(
                action("save", **(d | {"host": "127.0.0.1"})).status_code, 400
            )
            self.assertEqual(action("remove", id=d["id"]).status_code, 200)
            self.assertEqual(get()["devices"], [])

    def test_lan_management(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app

        cfg = {
            "lan": "192.168.1.0/24",
            "interface": "eth0",
            "hosts": ["lab.local"],
            "devices": [],
        }
        lan = "http://192.168.1.10:8080"
        tail = "http://100.64.0.1:8080"
        service = management(cfg, [], None, 8081, True, dashboard_access=app.can_manage)
        with patch.object(app, "config", cfg), patch.object(
            app, "local", {"192.168.1.10": "eth0", "100.64.0.1": "tailscale0"}
        ), patch.object(app, "peers", {"100.64.0.2"}):
            with TestClient(
                service, base_url=lan, client=("192.168.1.11", 4000)
            ) as client:
                self.assertEqual(client.get("/manage/devices").status_code, 403)
                cfg["lan_management"] = True
                self.assertEqual(client.get("/manage/devices").status_code, 403)
            import time
            with patch.multiple(app, tail_destination="100.64.0.1", tail_until=time.monotonic()+10,
                                peers={"100.64.0.2":"mobile"}), TestClient(
                service, base_url=tail, client=("100.64.0.2", 4000)
            ) as client:
                cfg.update(local_only=True, lan_management=False)
                r = client.get("/manage/devices")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(
                    client.get(
                        "/manage/devices", headers={"Host": "outside.invalid:8080"}
                    ).status_code,
                    403,
                )
                cfg["local_only"] = False
                payload = dict(
                    version=r.json()["version"],
                    name="Test",
                    model="Makera CNC",
                    host="192.168.1.20",
                )
                for headers in [
                    {"origin": "https://outside.invalid", "x-labtender": "manage"},
                    {"origin": tail},
                ]:
                    self.assertEqual(
                        client.post(
                            "/manage/save", json=payload, headers=headers
                        ).status_code,
                        403,
                    )
                self.assertEqual(
                    client.post(
                        "/manage/save",
                        json=payload,
                        headers={"origin": tail, "x-labtender": "manage"},
                    ).status_code,
                    200,
                )
            for url, ip in [
                (tail, "100.64.0.2"),
                (lan, "100.64.0.2"),
                (lan, "192.168.2.1"),
            ]:
                with TestClient(service, base_url=url, client=(ip, 4000)) as c:
                    self.assertEqual(
                        c.get(
                            "/manage/devices",
                            headers={"X-Forwarded-For": "192.168.1.11"},
                        ).status_code,
                        403,
                    )
                    self.assertEqual(
                        c.post(
                            "/manage/save",
                            json=payload,
                            headers={"origin": url, "x-labtender": "manage"},
                        ).status_code,
                        403,
                    )
