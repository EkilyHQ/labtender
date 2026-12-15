"""Synthetic LAN announcements only. No live devices or network required."""

import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import admin
import lan_discovery as lan
import mesh
from device_templates import BUILTINS, TemplateError, normalize
from discovery import announcement

ROWS = [("eth0", ipaddress.ip_network("192.168.31.0/24"), "192.168.31.2")]
HOST = "192.168.31.5"
CONFIG = dict(interface="eth0", lan="192.168.31.0/24", devices=[])
METER = dict(
    schemaVersion=2,
    driver="http-json",
    name="Room meter",
    category="环境",
    interval=10,
    metrics=[dict(label="温度", path="temp", unit="°C")],
)
RULE = dict(method="mdns", service="_http._tcp", namePrefix="Studio Meter")
SERIAL = "EXAMPLE0000123"


def packet(model):
    return (
        f"NOTIFY * HTTP/1.1\r\nUSN: {SERIAL}\r\nLocation: {HOST}\r\n"
        f"DevModel.bambu.com: {model}\r\nDevName.bambu.com: X2D\r\n\r\n"
    ).encode()


class Rules(unittest.TestCase):
    def test_rule_validation_and_optional_manual_template(self):
        self.assertNotIn("discovery", normalize(METER))
        self.assertEqual(normalize(METER | {"discovery": RULE})["discovery"], RULE)
        for rule in [
            None,
            False,
            {},
            RULE | {"url": "http://invalid"},
            RULE | {"namePrefix": ""},
            RULE | {"access_code": "no"},
            RULE | {"service": "_printer._udp"},
            RULE | {"service": "_http._tcp.local."},
            RULE | {"namePrefix": "*"},
            RULE | {"service": "_--._tcp"},
            RULE | {"service": "_a.b._tcp"},
            RULE | {"service": "_1._tcp"},
            RULE | {"method": "bambu"},
        ]:
            with self.subTest(rule=rule), self.assertRaises(TemplateError):
                normalize(METER | dict(discovery=rule))
        for models in (
            [],
            1,
            ["test", "Test"],
            [""],
            ["N*"],
            ["A\nB"],
            ["http://host"],
            ["A" * 97],
            ["1"] * 13,
        ):
            with self.subTest(models=models), self.assertRaises(TemplateError):
                normalize(
                    BUILTINS["bambu-a1"] | dict(discovery=dict(method="bambu", models=models))
                )

    def test_exact_model_and_old_recovery(self):
        for model, key in (
            ("N2S", "bambu-a1"),
            ("n6", "bambu-x2d"),
            ("A1", "bambu-a1"),
            ("N2S-mini", None),
            ("", None),
            ("X2D-Pro", None),
        ):
            for port in (1990, 2021):
                result = list(lan.from_packet(packet(model), HOST, port, {}))
                self.assertEqual(announcement(packet(model), HOST), SERIAL)
                self.assertEqual(lan.matches(result[0], BUILTINS), [key] if key else [])
        for invalid in (
            packet("N2S\r\nDevModel.bambu.com: N6"),
            packet("N2S") + b"A" * 4096,
            packet("N2S").replace(HOST.encode(), b"192.168.31.8"),
            packet("N2S\r\nNTS: ssdp:byebye"),
        ):
            self.assertFalse(list(lan.from_packet(invalid, HOST, 1990, {})))

    def test_duplicates_are_choices_unknown_does_not_inherit_selected_model(self):
        templates = BUILTINS | {"diy": BUILTINS["bambu-a1"] | dict(name="Workshop A1")}
        (hint,) = lan.from_packet(packet("N2S"), HOST, 2021, {})
        self.assertEqual(
            lan.suggestions([hint, hint], templates, [])[0]["templates"], ["bambu-a1", "diy"]
        )
        (unknown,) = lan.from_packet(packet("N7"), HOST, 2021, {})
        self.assertFalse(lan.suggestions([unknown], templates, [])[0]["templates"])
        for bad in ([hint, unknown], [hint, lan.Notice("192.168.31.88", "bambu", SERIAL)]):
            self.assertEqual(lan.suggestions(bad, templates, []), [])
        for known in ({"host": HOST}, {"serial": SERIAL, "enabled": False}):
            self.assertFalse(lan.suggestions([hint], templates, [known]))

    def test_studio_meter_works_from_imported_example(self):
        sensor = normalize(
            json.loads((Path(__file__).parents[1] / "examples/studio-meter.json").read_bytes())
        )
        kind = "_http._tcp.local."
        info = SimpleNamespace(port=8080, properties={})
        (hint,) = lan.from_service(kind, "Studio Meter 01." + kind, info, [HOST])
        self.assertEqual(lan.matches(hint, BUILTINS | {"studio": sensor}), ["studio"])

    def test_dns_service_not_txt_path_or_private_payload(self):
        uid = "2b6fe8e8-6ec2-4ab7-9bc2-799545721b2f"
        info = SimpleNamespace(
            port=631,
            properties={
                b"ty": b"Hannto Printer",
                b"product": b"(Hannto Printer)",
                b"USB_MFG": b"Princiao",
                b"usb_mdl": b"Smart 2 Pro",
                b"UUID": uid.encode(),
                b"path": b"/private",
            },
        )
        service = "Custom Name." + lan.IPP
        (printer,) = lan.from_service(lan.IPP, service, info, [HOST])
        result = lan.suggestions([printer], BUILTINS, [])
        self.assertEqual(result[0]["templates"], ["princiao-smart-2-pro"])
        self.assertNotIn(uid, str(result))
        self.assertNotIn("private", str(result))
        self.assertFalse(lan.suggestions([printer], BUILTINS, [{"ipp_uuid": uid}]))
        info.properties[b"USB_MFG"] = b"Other maker"
        (other,) = lan.from_service(lan.IPP, service, info, [HOST])
        self.assertFalse(lan.matches(other, BUILTINS))
        info.port = 9999
        self.assertFalse(list(lan.from_service(lan.IPP, service, info, [HOST])))
        templates = {"diy": normalize(METER | dict(discovery=RULE))}
        kind = "_http._tcp.local."
        info.properties = {b"url": b"http://example", b"password": b"private"}
        for name, expected in [("studio meter - 1", True), ("A Studio Meter", False)]:
            (n,) = lan.from_service(kind, name + "." + kind, info, [HOST])
            rows = lan.suggestions([n], templates, [])
            self.assertEqual(bool(rows), expected)
            if expected:
                self.assertEqual(
                    rows[0],
                    dict(
                        host=HOST,
                        driver="http-json",
                        templates=["diy"],
                        name=name,
                        model="",
                        port=9999,
                        service="_http._tcp",
                    ),
                )

    def test_udp_parser_must_match_template_and_prefix(self):
        custom = BUILTINS["makera-cnc"] | dict(
            discovery=dict(method="udp-status", namePrefix="Mill")
        )
        templates = {"custom": custom}
        for name, match in (("Mill X", True), ("Lab", False)):
            (hint,) = lan.from_packet(f"{name},{HOST},8080,1,Ready".encode(), HOST, 3333, templates)
            self.assertEqual(bool(lan.suggestions([hint], templates, [])), match)
        self.assertFalse(
            list(lan.from_packet(b"Mill,192.168.31.7,8080,1,Ready", HOST, 3333, templates))
        )

    def test_only_selected_lan(self):
        wifi = ("WLAN", ipaddress.ip_network("192.168.9.0/24"), "192.168.9.1")
        with patch("windows_host.networks", return_value=ROWS + [wifi]):
            self.assertEqual(lan.local_interfaces(CONFIG), ROWS)
            self.assertEqual(lan.local_interfaces(CONFIG | dict(interface="other")), [])
            self.assertEqual(lan.local_interfaces(CONFIG | dict(local_only=True)), ROWS + [wifi])
            self.assertEqual(
                lan.local_interfaces(CONFIG | dict(local_only=True, devices=[{}])), ROWS
            )
        for host in (
            "127.0.0.1",
            "192.168.31.0",
            "192.168.31.255",
            "192.168.31.2",
            "100.95.10.5",
            "192.168.32.10",
            "::1",
        ):
            self.assertFalse(lan.on_link(host, ROWS))
        self.assertTrue(lan.on_link(HOST, ROWS))
        self.assertFalse(lan.on_link(HOST, ROWS + [("Wi-Fi", ROWS[0][1], "192.168.31.4")]))

    def test_demo_has_no_lan_and_mesh_is_denied(self):
        self.assertFalse(mesh.permitted("POST", "/manage/discover"))
        with tempfile.TemporaryDirectory() as root, patch("lan_discovery.Survey") as survey:
            c = admin.management(
                CONFIG.copy(), [], Path(root), 8081, demo=True, dashboard_access=lambda r: True
            )
            with TestClient(c) as client:
                h = {"Origin": "http://testserver", "X-Labtender": "manage"}
                self.assertFalse(
                    client.post("/manage/discover", json={}, headers=h).json()["devices"]
                )
                for bad in (
                    {"refresh": 1},
                    {"interface": "all"},
                    {"url": "http://example"},
                    {"script": "echo"},
                ):
                    self.assertEqual(
                        client.post("/manage/discover", json=bad, headers=h).status_code, 400
                    )
                survey.assert_not_called()


class InMemorySurvey(unittest.IsolatedAsyncioTestCase):
    async def test_partial_network_failure_shared_jobs_and_expiry(self):
        def packets(rows, bambu, udp, emit):
            emit(next(lan.from_packet(packet("N2S"), HOST, 1990, udp)))

        nearby = lan.Nearby()
        with (
            patch("windows_host.networks", return_value=ROWS),
            patch("lan_discovery.broadcasts", side_effect=packets) as udp,
            patch("lan_discovery.browse", side_effect=OSError) as mdns,
        ):
            first = await nearby.search(CONFIG, BUILTINS)
            self.assertTrue(first["scanning"])
            job = nearby.active
            await nearby.search(CONFIG, BUILTINS, True)
            self.assertIs(nearby.active, job)
            await job.task
            result = await nearby.search(CONFIG, BUILTINS)
            self.assertFalse(result["scanning"])
            self.assertEqual(result["unavailable"], ["mDNS"])
            self.assertEqual(result["devices"][0]["templates"], ["bambu-a1"])
            self.assertEqual(udp.call_count, 1)
            self.assertEqual(mdns.call_count, 1)
            self.assertEqual(
                (await nearby.search(CONFIG | dict(devices=[dict(host=HOST)]), BUILTINS))[
                    "devices"
                ],
                [],
            )
            job.started -= 60
            await nearby.search(CONFIG, BUILTINS)
            self.assertIsNot(nearby.active, job)
            await nearby.active.task

    async def test_disconnected_host_never_opens_a_socket(self):
        with (
            patch("windows_host.networks", return_value=[]),
            patch("lan_discovery.broadcasts") as worker,
        ):
            job = lan.Survey(CONFIG, BUILTINS)
            await job.task
            self.assertEqual(
                job.snapshot([]), dict(scanning=False, unavailable=["局域网接口"], devices=[])
            )
            worker.assert_not_called()
