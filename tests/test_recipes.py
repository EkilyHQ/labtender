"""V2 templates must work without looking up a model or a built-in identifier."""

import copy
import json
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException

import camera
import device_templates as lib
import jobs
import photo
from device_adapters import DRIVERS, adapter
from materials import Inventory
from printers import Printer, normalize
from protocols import PROTOCOLS

ROW = dict(
    id="simulator", name="Demo", host="192.0.2.33", templateId="custom-" + "a" * 32
)
LAN = "192.0.2.0/24"


def custom(key, **options):
    spec = copy.deepcopy(lib.BUILTINS[key])
    spec.update(name="My configuration", model="Workshop test")
    spec["options"].update(options)
    return lib.normalize(spec)


def mock_printer(spec):
    p = Printer.__new__(Printer)
    p.model = spec["model"]
    p.profile = lib.compile_template(spec)
    p.info = dict(id="mock", name="Unit") | lib.public_info(ROW["templateId"], spec)
    p.client = Mock(serial="example")
    p.lock = Lock()
    p.subscribed(p.client, None, 0, [], None)
    return p


def feed(printer, **values):
    printer.receive(None, None, SimpleNamespace(payload=json.dumps({"print": values})))
    return printer.snapshot()


class RecipeTests(TestCase):
    def test_shipped_files_are_complete_standalone_templates(self):
        root = Path(__file__).resolve().parents[1] / "templates"
        exports = {p.stem: json.loads(p.read_text()) for p in root.glob("*.json")}
        self.assertEqual(exports, lib.BUILTINS)
        self.assertEqual(set(PROTOCOLS), set(DRIVERS))
        with (
            patch.dict(lib.BUILTINS, {}, clear=True),
            patch.dict(lib.LEGACY_PROFILES, {}, clear=True),
        ):
            for spec in exports.values():
                with self.subTest(model=spec["model"]):
                    self.assertEqual(spec, lib.normalize(spec))
                    meta = PROTOCOLS[spec["driver"]].describe(
                        DRIVERS[spec["driver"]].inputs
                    )
                    self.assertEqual(
                        set(spec["options"]),
                        {f["key"] for s in meta["sections"] for f in s["fields"]},
                    )
                    self.assertEqual(
                        set(spec.get("bindings", {})),
                        {f["key"] for f in meta["bindings"]},
                    )
                    self.assertNotIn("profile", spec)
                    if spec["driver"] == "bambu":
                        self.assertEqual(
                            feed(
                                mock_printer(spec), gcode_state="RUNNING", mc_percent=24
                            )["progress"],
                            24,
                        )
                    else:
                        device = adapter(
                            ROW | dict(model=spec["model"]), spec, None, LAN
                        )
                        self.assertEqual(
                            device.snapshot()["templateName"], spec["name"]
                        )

    def test_v1_device_identity_and_reader_are_preserved(self):
        for k, base in lib.BUILTINS.items():
            old = dict(
                schemaVersion=1, profile=k, name="Old copy", panels=base["panels"][1:]
            )
            cfg = dict(
                devices=[ROW | dict(model=base["model"])],
                templates={ROW["templateId"]: old},
            )
            saved = copy.deepcopy(cfg)
            result = lib.prepare(cfg)[ROW["templateId"]]
            self.assertEqual(
                result, base | dict(name="Old copy", panels=base["panels"][1:])
            )
            self.assertEqual(saved["templates"], cfg["templates"])
            self.assertEqual(
                cfg["devices"][0], saved["devices"][0] | dict(enabled=True)
            )
            self.assertTrue(lib.same_reader(result, base))
        raw = dict(
            schemaVersion=1,
            profile="http-json",
            name="Meter",
            interval=5,
            category="Flow",
            metrics=[dict(label="Rate", path="reading", unit="L")],
        )
        self.assertEqual(lib.normalize(raw)["driver"], "http-json")
        with self.assertRaises(lib.TemplateError):
            lib.normalize(raw | dict(options={}))

    def test_changed_numeric_mapping_changes_stream_and_history(self):
        spec = custom("bambu-a1")
        spec["bindings"].update(
            progress="testPercent",
            minutes="testEta",
            nozzle="tipTemp",
            speed="multiplier",
        )
        p = mock_printer(lib.normalize(spec))
        first = feed(
            p,
            gcode_state="RUNNING",
            subtask_name="Fixture",
            mc_percent=99,
            mc_remaining_time=999,
            testPercent=17,
            testEta=21,
            tipTemp=205,
            multiplier=83,
        )
        self.assertEqual((first["progress"], first["minutes"]), (17, 21))
        self.assertEqual(first["readings"]["speed"]["percent"], 83)
        self.assertEqual(first["temperatures"]["nozzle"], [205, None])
        self.assertEqual(feed(p, mc_percent=72)["progress"], 17)
        self.assertEqual(feed(p, testPercent=42)["progress"], 42)
        self.assertEqual(p.events.drain()[-1]["progress"], 42)
        self.assertIsNone(feed(p, testPercent="invalid")["progress"])
        self.assertNotIn("testPercent", json.dumps(p.snapshot()))

    def test_unknown_model_uses_selected_camera_and_slice_protocol(self):
        for key in ("bambu-a1", "bambu-x2d"):
            spec = custom(key)
            p = mock_printer(spec)
            p.code = "testing"
            jpeg = key == "bambu-a1"
            with (
                patch(
                    "camera.frames", return_value=((b"input", True) for _ in range(1))
                ),
                patch("camera.decode", return_value=b"decoded"),
            ):
                self.assertEqual(camera.read_frame(p), b"input" if jpeg else b"decoded")
            with (
                patch("jobs.Connection") as conn,
                patch("jobs.Archive"),
                patch("jobs.external") as ftp,
                patch("jobs.Internal") as internal,
            ):
                jobs.fetch(p, "fixture", 1)
                self.assertEqual(ftp.called, jpeg)
                self.assertEqual(internal.called, not jpeg)
                if not jpeg:
                    conn.return_value.open.assert_called_once_with(6000)
                    internal.return_value.download.assert_called_once_with(
                        "fixture.gcode.3mf"
                    )

    def test_same_model_different_geometry_and_ams(self):
        report = dict(
            gcode_state="RUNNING",
            chamber_temper=30,
            big_fan1_speed=7,
            device={"extruder": {"info": [dict(id=1, temp=220)]}},
            ams=dict(
                tray_exist_bits="1",
                tray_is_bbl_bits="1",
                ams=[
                    dict(
                        id=0,
                        temp=30,
                        humidity_raw=44,
                        tray=[
                            dict(
                                id=0,
                                tray_type="PLA",
                                tray_color="FF0000FF",
                                tray_uuid="f" * 32,
                                remain=51,
                            )
                        ],
                    )
                ],
            ),
        )
        for key, capable in [("bambu-a1", False), ("bambu-x2d", True)]:
            spec = custom(key)
            p = mock_printer(spec)
            snap = feed(p, **report)
            self.assertEqual("tool1" in snap["temperatures"], capable)
            self.assertEqual("chamber" in snap["temperatures"], capable)
            self.assertEqual("aux" in snap["readings"]["fanLevels"], capable)
            self.assertEqual(bool(snap["readings"]["amsEnvironment"]), capable)
            self.assertEqual(snap["materials"][0]["remaining"], 51 if capable else None)
            inv = Inventory(None)
            inv.collect([(snap, *p.reports.drain(True))])
            record = inv.response()["items"][0]
            self.assertEqual(record["remainingSupported"], capable)
            self.assertEqual(record["remaining"], 51 if capable else None)
        bare = custom("bambu-a1", feeder="none")
        report.update(ams_status=512)
        report["ams"].update(tray_reading_bits="1")
        snapshot = normalize(report, lib.compile_template(bare))
        self.assertEqual(snapshot["materials"], [])
        self.assertNotIn("rfid", snapshot["readings"])
        self.assertNotIn("feeding", snapshot["readings"])

    def test_reject_unsafe_or_impossible_recipes(self):
        base = copy.deepcopy(lib.BUILTINS["bambu-a1"])
        for field, value in [
            ("files", "internal"),
            ("feeder", "ams"),
            ("remaining", True),
            ("amsEnvironment", True),
            ("tools", "dual"),
            ("camera", "none"),
            ("camera", "http://example.invalid"),
            ("auxFans", 1),
            ("host", "private"),
            ("exec", "not supported"),
        ]:
            with (
                self.subTest(field=field, value=value),
                self.assertRaises(lib.TemplateError),
            ):
                lib.normalize(base | dict(options=base["options"] | {field: value}))
        for source in (
            "access_code",
            "secret",
            "apiKey",
            "/path",
            "x.y",
            "f()",
            "mc_remaining_time",
        ):
            with self.assertRaises(lib.TemplateError):
                lib.normalize(
                    base | dict(bindings=base["bindings"] | dict(progress=source))
                )
        for invalid in [
            dict(driver="plugin"),
            dict(profile="bambu-a1"),
            dict(serial="private"),
            dict(bindings={}),
        ]:
            with self.assertRaises(lib.TemplateError):
                lib.normalize(base | invalid)
        with self.assertRaises(lib.TemplateError):
            custom("makera-cnc", addressColumn=5)
        with self.assertRaises(lib.TemplateError):
            custom("princiao-smart-2-pro", manufacturer="Lab;MDL:Injected")

    def test_ipp_pins_declared_identity_queries_and_poll_interval(self):
        spec = custom(
            "princiao-smart-2-pro",
            manufacturer="Demo",
            interval=45,
            jobs=False,
            ribbon=False,
        )
        p = adapter(ROW | dict(model=spec["model"]), spec, None, LAN)
        attributes = (
            "printer-device-id (text) = MFG:Demo;MDL:Workshop test;\n"
            "printer-state (enum) = idle\nmarker-types (keyword) = ink-ribbon\nmarker-levels (integer) = 87"
        )
        with self.assertRaises(ValueError):
            photo.parse(attributes)
        with (
            patch("photo.query_jobs") as query,
            patch(
                "photo.subprocess.run", return_value=SimpleNamespace(stdout=attributes)
            ),
            patch.object(
                p.ending, "wait", side_effect=lambda _: p.ending.set()
            ) as delay,
        ):
            p.poll()
            query.assert_not_called()
            delay.assert_called_once_with(45)
        self.assertTrue(p.snapshot()["online"])
        self.assertIsNone(p.snapshot()["ribbon"])
        self.assertIsNone(p.drain_jobs())

    def test_passive_column_map_and_expiry(self):
        spec = custom(
            "makera-cnc",
            columns=4,
            nameColumn=2,
            addressColumn=1,
            statusColumn=4,
            timeout=30,
        )
        machine = adapter(ROW | dict(model=spec["model"]), spec, None, LAN)
        packet = b"192.0.2.33,Demo,2222,Busy"
        machine.accept(packet, "192.0.2.9")
        self.assertFalse(machine.snapshot()["online"])
        with patch("cnc.time.time", return_value=100):
            machine.accept(packet, ROW["host"])
        with patch("cnc.time.time", return_value=120):
            self.assertEqual(machine.snapshot()["state"], "Busy")
        with patch("cnc.time.time", return_value=131):
            self.assertFalse(machine.snapshot()["online"])


class DisabledReaders(IsolatedAsyncioTestCase):
    async def test_no_camera_or_archive_requests_when_sources_are_disabled(self):
        with patch.dict("os.environ", LABTENDER_DEMO="1"):
            import app
        spec = copy.deepcopy(lib.BUILTINS["bambu-a1"])
        spec["options"].update(camera="none", files="none")
        spec["panels"].remove("camera")
        p = mock_printer(lib.normalize(spec))
        p.camera = Mock()
        p.job = Mock()
        with patch.object(app, "printers", [p]):
            for request in (
                app.live("mock", Mock()),
                app.snapshot("mock"),
                app.job("mock", "id"),
            ):
                with self.assertRaises(HTTPException) as error:
                    await request
                self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(p.camera.mock_calls, [])
        self.assertEqual(p.job.mock_calls, [])
