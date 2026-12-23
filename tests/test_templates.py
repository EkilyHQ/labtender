"""Public fixtures only. No physical device, network or private config is required."""

import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

import device_templates as lib
from admin import management, validate
from device_adapters import DRIVERS, adapter, bind
from json_device import MAX_BODY, JsonDevice, check_endpoint, extract, fetch_document
from protocols import PROTOCOLS

LAN = "192.168.8.0/24"
URL = "http://127.0.0.1:8081"
HEADERS = {"origin": URL, "x-labtender": "manage"}
SPEC = {
    "schemaVersion": 2,
    "name": "Lab meter",
    "driver": "http-json",
    "category": "环境监测",
    "interval": 15,
    "metrics": [
        {"label": "温度", "path": "data.0.temp", "unit": "°C"},
        {"label": "工作", "path": "data.0.active", "unit": ""},
    ],
}
READING = {"data": [{"temp": 0, "active": False, "password": "private"}]}
METER = dict(name="Test", host="192.168.8.100", port=8000, path="/status")
A1 = dict(
    name="Bambu Lab A1",
    host="192.168.8.101",
    serial="SERIAL0001",
    code="TEST1234",
    certificate_sha256="a" * 64,
    id="printer",
)


class TemplateTests(unittest.TestCase):
    def test_examples_are_importable_and_old_devices_are_not_reassigned(self):
        root = Path(__file__).resolve().parent.parent
        config = json.loads((root / "deploy/example.json").read_text())
        templates = lib.prepare(config)
        self.assertEqual(
            [d["model"] for d in config["devices"]],
            ["A1", "X2D", "Smart 2 Pro"],
        )
        for row in config["devices"]:
            self.assertIn(row["templateId"], templates)
        definition = json.loads((root / "examples/environment.json").read_text())
        self.assertEqual(lib.normalize(definition), definition)
        config.update(
            templates=[], devices=[dict(A1, model="A1", templateId="makera-cnc")]
        )
        self.assertEqual(lib.prepare(config), lib.BUILTINS)
        self.assertEqual(config["devices"][0]["templateId"], "makera-cnc")
        self.assertEqual(lib.configured(config), [])

    def test_existing_configs_and_profile_capabilities(self):
        cfg = {
            "devices": [
                dict(A1),
                dict(id="x", name="Renamed", model="X2D", enabled=False),
                dict(id="photo", name="Photo", model="Smart 2 Pro"),
                dict(id="mill", name="Mill", model="Makera CNC"),
            ]
        }
        templates = lib.prepare(cfg)
        self.assertEqual([d["templateId"] for d in lib.configured(cfg)], list(lib.BUILTINS))
        self.assertEqual(cfg["devices"][-1], dict(id="mill", name="Mill", model="Makera CNC"))
        self.assertFalse(cfg["devices"][1]["enabled"])
        self.assertEqual(
            cfg["devices"][0],
            A1 | dict(enabled=True, model="A1", templateId="bambu-a1"),
        )
        self.assertEqual(set(DRIVERS), {p.driver for p in PROTOCOLS.values()})
        for definition in templates.values():
            self.assertEqual(
                lib.normalize(json.loads(json.dumps(definition))), definition
            )
        a1, x2d = (lib.public_info(k, templates[k]) for k in list(templates)[:2])
        self.assertEqual(
            (a1["cameraStream"], a1["remainingSupported"]), ("mjpeg", False)
        )
        self.assertEqual(
            (x2d["cameraStream"], x2d["remainingSupported"]), ("fmp4", True)
        )
        self.assertTrue(x2d["manualExternal"])
        self.assertNotIn("code", json.dumps(templates))

    def test_failed_closed_template_resolution(self):
        key = "custom-" + "a" * 32
        cfg = dict(
            templates={key: SPEC | {"host": "not allowed"}, "bambu-a1": SPEC},
            devices=[dict(A1, templateId=key), dict(A1, id="other")],
        )
        templates = lib.prepare(cfg)
        self.assertNotIn(key, templates)
        self.assertEqual(templates["bambu-a1"], lib.BUILTINS["bambu-a1"])
        with self.assertRaises(HTTPException) as error:
            validate(dict(templateId=key), None, LAN, templates)
        self.assertEqual(error.exception.status_code, 400)

    def test_only_declared_fields_can_be_imported(self):
        bad = [
            [],
            None,
            SPEC | {"schemaVersion": True},
            SPEC | {"schemaVersion": 3},
            SPEC | {"name": "\0"},
            SPEC | {"host": "192.168.8.1"},
            SPEC | {"code": "private"},
            SPEC | {"serial": "private"},
            SPEC | {"templateId": "x"},
            SPEC | {"profile": "python"},
            SPEC | {"url": "http://other.invalid"},
            SPEC | {"command": "no"},
            SPEC | {"category": "CNC"},
            SPEC | {"interval": True},
            SPEC | {"interval": 4},
            SPEC | {"interval": 3601},
            SPEC | {"metrics": []},
            SPEC | {"metrics": SPEC["metrics"] * 7},
            SPEC | {"metrics": [SPEC["metrics"][0]] * 2},
            SPEC | {"metrics": [{"path": "data", "label": "OK", "fn": "x"}]},
            dict(schemaVersion=2, name="Mill", driver="udp-status", panels=[]),
            lib.BUILTINS["bambu-a1"] | {"features": ["remaining"]},
        ]
        for path in (
            "a..b",
            "user.password",
            "__proto__.secret",
            "arr[0]",
            "x()",
            "x/y",
            "apiKey",
            "constructor.key",
        ):
            bad.append(SPEC | {"metrics": [dict(path=path, label="Value")]})
        for definition in bad:
            with (
                self.subTest(definition=definition),
                self.assertRaises(lib.TemplateError),
            ):
                lib.normalize(definition)

    def test_values_are_bounded_scalars(self):
        fields = SPEC["metrics"]

        def metrics(value):
            return [m["value"] for m in extract(value, fields)]

        self.assertEqual(metrics(READING), [0, False])
        self.assertEqual(
            metrics({"data": [{"temp": 23.7, "active": "Running"}]}), [23.7, "Running"]
        )
        self.assertEqual(metrics({"data": [{"temp": [], "active": {}}]}), [None, None])
        self.assertEqual(metrics(None), [None, None])
        for value in (float("nan"), float("inf"), 10**70, "\ud800", "\n", "x" * 81):
            self.assertEqual(metrics({"data": [dict(temp=value)]}), [None, None])
        self.assertNotIn("private", json.dumps(extract(READING, fields)))

    def test_instance_validation_and_local_target(self):
        with patch("json_device.psutil.net_if_addrs", return_value={}):
            check_endpoint(METER, LAN)
            for name, forbidden in (
                (
                    "host",
                    [
                        "192.168.8.0",
                        "192.168.8.255",
                        "192.168.9.2",
                        "127.0.0.1",
                        "example.invalid",
                    ],
                ),
                ("port", [0, 65536, False, "80"]),
                (
                    "path",
                    [
                        "//host/status",
                        "http://host",
                        "/../config",
                        "/a/%2e",
                        "/status?key=secret",
                        "/status#frag",
                        "/a\\b",
                        "/a\r\nX:1",
                        "/" + "a" * 200,
                    ],
                ),
            ):
                for value in forbidden:
                    with self.subTest(value=value), self.assertRaises(ValueError):
                        check_endpoint(METER | {name: value}, LAN)
        import socket

        own = SimpleNamespace(family=socket.AF_INET, address=METER["host"])
        with (
            patch("json_device.psutil.net_if_addrs", return_value={"eth0": [own]}),
            self.assertRaises(ValueError),
        ):
            check_endpoint(METER, LAN)
        for host, net in (
            ("127.0.0.1", "127.0.0.0/8"),
            ("169.254.1.2", "169.254.0.0/16"),
            ("8.8.8.8", "8.8.8.0/24"),
        ):
            with self.assertRaises(ValueError):
                check_endpoint(METER | dict(host=host), net)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_redirects_proxies_credentials_or_unbounded_replies(self):
        async def run(status, body, **headers):
            async def chunks():
                yield body[:4]
                yield body[4:]

            async def respond(req):
                self.assertEqual(req.method, "GET")
                self.assertEqual(str(req.url), "http://192.168.8.100:8000/status")
                self.assertNotIn("authorization", req.headers)
                self.assertEqual(req.headers["accept-encoding"], "identity")
                return httpx.Response(status, content=chunks(), headers=headers)

            create = httpx.AsyncClient

            def client(**kwargs):
                self.assertFalse(kwargs["follow_redirects"])
                self.assertFalse(kwargs["trust_env"])
                return create(transport=httpx.MockTransport(respond), **kwargs)

            with patch("json_device.httpx.AsyncClient", side_effect=client):
                return await fetch_document(METER, LAN)

        self.assertEqual(await run(200, b'{"v":0}'), {"v": 0})
        for status, body in [
            (302, b"{}"),
            (403, b"{}"),
            (200, b"x" * (MAX_BODY + 1)),
            (200, b"not json"),
        ]:
            with self.assertRaises(ValueError):
                await run(status, body, location="http://other.invalid/")
        with self.assertRaises(ValueError):
            await run(200, b"{}", **{"content-encoding": "gzip"})

    async def test_late_response_cannot_overwrite_updated_template(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def fetch(row, network):
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await release.wait()
                return READING
            return {"status": False}

        row = METER | dict(id="meter", templateId="local", model="HTTP JSON")
        with patch("json_device.fetch_document", side_effect=fetch):
            meter = adapter(row, SPEC, None, LAN)
            meter.start()
            try:
                await asyncio.wait_for(started.wait(), 2)
                renamed = lib.normalize(
                    SPEC
                    | dict(name="New map", metrics=[dict(label="开关", path="status")])
                )
                bind(meter, "local", renamed)
                release.set()
                await asyncio.wait_for(meter.ready.wait(), 2)
                snapshot = meter.snapshot()
                self.assertEqual(calls, 2)
                self.assertEqual(snapshot["templateName"], "New map")
                self.assertEqual(
                    snapshot["metrics"], [{"label": "开关", "unit": "", "value": False}]
                )
                self.assertTrue(snapshot["online"])
            finally:
                meter.stop()
                await asyncio.gather(meter.worker, return_exceptions=True)

    async def test_poll_recovers_and_discards_previous_values(self):
        responses = [READING, {}, OSError(), READING]
        row = METER | dict(id="m", templateId="local", model="HTTP JSON")
        with patch("json_device.fetch_document", side_effect=responses):
            meter = adapter(row, SPEC, None, LAN)
            self.assertIsInstance(meter, JsonDevice)
            meter.start()
            try:
                for i, online in enumerate([True, False, False, True]):
                    if i:
                        meter.ready.clear()
                        meter.wake.set()
                    await asyncio.wait_for(meter.ready.wait(), 1)
                    d = meter.snapshot()
                    self.assertEqual(d["online"], online)
                    self.assertIsNotNone(d["updated"])
                    self.assertEqual(d["metrics"][0]["value"], 0 if online else None)
                    self.assertEqual(d["categoryLabel"], SPEC["category"])
                    for text in (
                        "data.0.",
                        "192.168.",
                        "/status",
                        "password",
                        "private",
                    ):
                        self.assertNotIn(text, json.dumps(d))
            finally:
                meter.stop()
                await asyncio.gather(meter.worker, return_exceptions=True)
            self.assertTrue(meter.worker.cancelled())


class ManagementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = dict(lan=LAN, devices=[dict(A1, enabled=False)])
        self.live = []
        service = management(
            self.cfg, self.live, self.home, 8081, identity={"nodeId": "here"}
        )
        self.client = self.enterContext(
            TestClient(service, base_url=URL, client=("127.0.0.1", 1234))
        )
        self.addCleanup(self.stop)

    def stop(self):
        for device in self.live:
            device.stop()

    def get(self):
        return self.client.get("/manage/devices").json()

    def post(self, route, **body):
        payload = dict(version=self.get()["version"]) | body
        return self.client.post("/manage/" + route, headers=HEADERS, json=payload)

    def save(self, definition, **args):
        r = self.post("templates/save", definition=definition, **args)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["id"]

    def test_certificate_review_stops_before_mqtt_and_save(self):
        data = dict(name="Printer", templateId="bambu-a1", serial="SERIAL0002",
                    host="192.168.8.102", code="TEST1234")
        pin = "b" * 64
        candidate = Mock()
        candidate.enrollment_pin.return_value = pin
        with patch("admin.adapter", return_value=candidate):
            for action in ("test", "save"):
                response = self.post(action, **data)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["certificateCandidate"], pin)
                self.assertNotIn(data["code"], response.text)
                candidate.start.assert_not_called()
                self.assertFalse((self.home / "config.json").exists())
            candidate.enrollment_pin.reset_mock()
            with patch("device_adapters.wait_online", new=AsyncMock(return_value=False)):
                candidate.client.verified = True
                candidate.connected = True
                response = self.post("test", **data, certificate_sha256=pin)
                self.assertEqual(response.status_code, 200, response.text)
                candidate.enrollment_pin.assert_not_called()
                candidate.start.assert_called_once()
                self.assertFalse((self.home / "config.json").exists())

    def test_preview_is_local_and_does_not_commit(self):
        before = self.get()
        self.assertNotIn(A1["code"], json.dumps(before))
        self.assertNotIn(A1["serial"], json.dumps(before["templates"]))
        r = self.post("templates/preview", definition=SPEC, sample=json.dumps(READING))
        self.assertEqual(r.json()["metrics"][1]["value"], False)
        self.assertNotIn("private", r.text)
        self.assertEqual(self.get(), before)
        for spec in (SPEC | {"code": "secret"}, SPEC | {"schemaVersion": 3}):
            r = self.post("templates/preview", definition=spec)
            self.assertEqual(r.status_code, 400)
            self.assertNotIn("secret", r.text)
        self.assertEqual(
            self.post("templates/preview", definition=SPEC, sample="bad").status_code,
            400,
        )
        self.assertEqual(
            self.post(
                "templates/preview", definition=SPEC, sample="x" * 132000
            ).status_code,
            413,
        )
        self.assertFalse((self.home / "config.json").exists())

    def test_owner_version_builtin_and_storage_guards(self):
        before = self.get()
        for op in ("preview", "save", "remove"):
            path = "templates/" + op
            self.assertEqual(
                self.client.post("/manage/" + path, json={}).status_code, 403
            )
            self.assertEqual(
                self.post(path, nodeId="other", definition=SPEC).status_code, 403
            )
            self.assertEqual(
                self.post(path, version="old", definition=SPEC).status_code, 409
            )
        for op in ("save", "remove"):
            self.assertEqual(
                self.post(
                    "templates/" + op, id="bambu-a1", definition=SPEC
                ).status_code,
                403,
            )
        with patch("admin.persist", side_effect=OSError):
            self.assertEqual(
                self.post("templates/save", definition=SPEC).status_code, 503
            )
        self.assertEqual(before, self.get())
        key = self.save(SPEC)
        self.assertEqual(self.post("templates/save", definition=SPEC).status_code, 409)
        self.assertEqual(
            self.post(
                "templates/remove", version=before["version"], id=key
            ).status_code,
            409,
        )
        self.assertEqual(self.post("templates/remove", id=key).status_code, 200)
        self.assertEqual(self.cfg["templates"], {})
        self.assertEqual(self.cfg["devices"][0]["code"], A1["code"])

    def test_copy_and_rebind_legacy_device_without_changing_identity(self):
        copy_a1 = lib.BUILTINS["bambu-a1"] | dict(name="Quiet A1", panels=["materials"])
        key = self.save(copy_a1)
        r = self.post("save", id="printer", templateId=key, name="Desk")
        self.assertEqual(r.status_code, 200)
        d = self.cfg["devices"][0]
        for field in ("id", "serial", "code", "certificate_sha256", "host"):
            self.assertEqual(d[field], A1[field])
        self.assertFalse(d["enabled"])
        self.assertEqual(
            self.post("save", id="printer", templateId="makera-cnc").status_code, 400
        )
        self.assertEqual(self.post("templates/remove", id=key).status_code, 409)
        self.assertEqual(
            self.post("templates/save", id=key, definition=SPEC).status_code, 409
        )
        self.assertEqual(
            self.post("save", id="printer", templateId="bambu-a1").status_code, 200
        )
        self.assertEqual(self.post("templates/remove", id=key).status_code, 200)

    def test_rebinding_a_live_printer_reuses_equivalent_reader_and_checks_changes(self):
        # Keep the same running connection and identity when only metadata changes.
        old = self.cfg["devices"][0]
        old["enabled"] = True
        base = lib.BUILTINS["bambu-a1"]
        running = SimpleNamespace(
            info=dict(id=old["id"], name=old["name"])
            | lib.public_info("bambu-a1", base),
            snapshot=lambda: dict(online=True),
            stop=Mock(),
        )
        self.live.append(running)
        copied = base | dict(name="Independent A1")
        key = self.save(copied)
        with patch("admin.adapter") as open_device:
            r = self.post("save", id=old["id"], templateId=key)
            self.assertEqual(r.status_code, 200, r.text)
            open_device.assert_not_called()
        self.assertEqual(running.info["templateId"], key)
        self.assertEqual(self.cfg["devices"], [old | dict(templateId=key)])
        self.assertEqual(
            lib.prepare(json.loads((self.home / "config.json").read_text()))[key],
            copied,
        )

        # In-use hardware rules cannot be edited underneath an active client.
        changed = copied | dict(
            name="Alternate field",
            bindings=base["bindings"] | dict(progress="other_pct"),
        )
        self.assertEqual(
            self.post("templates/save", id=key, definition=changed).status_code, 409
        )
        different = self.save(changed)
        before = (self.home / "config.json").read_bytes()
        candidate = SimpleNamespace(
            client=SimpleNamespace(verified=True),
            connected=True,
            start=Mock(),
            stop=Mock(),
            profile=lib.compile_template(changed),
        )
        with (
            patch("admin.adapter", return_value=candidate) as open_device,
            patch("device_adapters.wait_online", new=AsyncMock(return_value=False)),
        ):
            response = self.post("save", id=old["id"], templateId=different)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(open_device.call_args.args[1], changed)
        candidate.start.assert_called_once()
        candidate.stop.assert_called_once()
        running.stop.assert_not_called()
        self.assertIs(self.live[0], running)
        self.assertEqual(running.info["templateId"], key)
        self.assertEqual(self.cfg["devices"], [old | dict(templateId=key)])
        self.assertEqual((self.home / "config.json").read_bytes(), before)

    def test_live_shared_mapping_survives_restart_without_saving_samples(self):
        key = self.save(SPEC)
        device = METER | dict(templateId=key, code="ignored", serial="ignored")
        with patch("json_device.fetch_document", new=AsyncMock(return_value=READING)):
            r = self.post("test", **device)
            self.assertEqual(r.json(), dict(json=True, fields=True))
            self.assertFalse(self.live)
            for addr in ("192.168.8.102", "192.168.8.103"):
                r = self.post("save", **(device | dict(host=addr)))
                self.assertEqual(r.status_code, 200, r.text)
            before = copy.deepcopy(self.cfg["devices"])
            self.assertEqual(
                self.post(
                    "save", **(device | dict(host=before[1]["host"]))
                ).status_code,
                409,
            )
            self.assertEqual(len(self.live), 2)
            for instance in before[1:]:
                self.assertNotIn("code", instance)
                self.assertNotIn("serial", instance)
            renamed = SPEC | dict(name="Meters", category="测试区")
            with patch("admin.persist", side_effect=OSError):
                self.assertEqual(
                    self.post("templates/save", id=key, definition=renamed).status_code,
                    503,
                )
                self.assertTrue(
                    all(p.info["templateName"] == SPEC["name"] for p in self.live)
                )
            self.save(renamed, id=key)
            self.assertTrue(all(p.info["templateName"] == "Meters" for p in self.live))
            self.assertTrue(all(p.info["categoryLabel"] == "测试区" for p in self.live))
            self.assertEqual(self.cfg["devices"], before)
            path = self.home / "config.json"
            saved = json.loads(path.read_text())
            self.assertNotIn("private", path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(lib.prepare(saved)[key], renamed)
            self.assertEqual(saved["devices"], before)
            self.assertEqual(self.post("disable", id=before[1]["id"]).status_code, 200)
            self.assertEqual(self.post("templates/remove", id=key).status_code, 409)
            for row in before[1:]:
                self.assertEqual(self.post("remove", id=row["id"]).status_code, 200)
            self.assertEqual(self.post("templates/remove", id=key).status_code, 200)
            self.assertFalse(self.live)

    def test_shared_gateway_requires_distinct_reading_endpoints(self):
        key = self.save(SPEC)
        with patch("json_device.fetch_document", new=AsyncMock(return_value=READING)):
            first = self.post("save", templateId=key, **METER)
            second = self.post("save", templateId=key, **(METER | {"path": "/meter-b"}))
            self.assertEqual((first.status_code, second.status_code), (200, 200))
            self.assertNotEqual(first.json()["id"], second.json()["id"])
            self.assertEqual(
                self.post("save", templateId=key, **METER).status_code, 409
            )
            self.assertEqual(
                self.post("save", templateId="princiao-smart-2-pro", **METER).status_code, 409
            )
            self.assertEqual(
                self.post(
                    "save", templateId=key, **(METER | {"host": A1["host"]})
                ).status_code,
                409,
            )

    def test_missing_fields_or_connection_failure_preserves_config(self):
        key = self.save(SPEC)
        for result in ({}, OSError()):
            with patch("json_device.fetch_document", side_effect=[result]):
                response = self.post("save", templateId=key, **METER)
                self.assertEqual(response.status_code, 422)
                self.assertFalse(response.json()["checks"]["fields"])
                self.assertFalse(self.live)
                self.assertEqual(len(self.cfg["devices"]), 1)
