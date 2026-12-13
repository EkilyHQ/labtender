"""No real network traffic. The only allowed moves preserve the original device."""

import asyncio
import ipaddress
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import nodes
from admin import management
from cnc import CNC
from discovery import Announcements, announcement, ipp_hosts, usable
from photo import Photo, printer_uuid
from recovery import free_moves

BASE = "http://127.0.0.1:8081"
LAN = "192.168.1.0/24"
LOCAL = {"192.168.1.10": "eth0", "192.168.1.11": "wlan0"}
OLD, NEW = "192.168.1.101", "192.168.1.102"
UID = "131a698c-923a-4fb5-92e5-869dfb2dd188"
OTHER = "78eb4630-6715-402e-b2a4-d188a0d65e7f"


def bambu(key="a", host=OLD):
    return dict(id=key, name=key, templateId="bambu-a1", serial="TEST0000" + key,
                host=host, code="12345678", certificate_sha256="a" * 64)


def notice(host=NEW, serial="TEST0000a"):
    return f"NOTIFY * HTTP/1.1\r\nLocation: {host}\r\nUSN: {serial}\r\n\r\n".encode()


def photo():
    return dict(id="photo", name="Photo", templateId="princiao-smart-2-pro", host=OLD)


class DiscoveryTests(unittest.TestCase):
    def test_strict_lan_and_multicast_hints(self):
        subnet = ipaddress.ip_network(LAN)
        self.assertTrue(usable(NEW, subnet, LOCAL))
        for ip in (*LOCAL, "192.168.1.0", "192.168.1.255", "192.168.2.2",
                   "127.0.0.1", "100.64.0.1", "8.8.8.8", "::1", "printer.local"):
            self.assertFalse(usable(ip, subnet, LOCAL))
        self.assertEqual(announcement(notice(), NEW), "TEST0000a")
        for packet in [notice(OLD), notice("http://" + NEW), b"bad", notice(serial="a"),
                       notice().replace(b"USN", b"USN: OTHER0000\r\nUSN"),
                       notice().replace(b"USN", b"NTS: ssdp:byebye\r\nUSN"),
                       notice() + b"x" * 4096]:
            self.assertIsNone(announcement(packet, NEW))

    def test_collector_rejoins_and_discards_old_announcements(self):
        reader = Announcements()
        network = ipaddress.ip_network(LAN)
        serials = {"TEST0000a"}
        def read(addr):
            return reader.read(addr, serials, network, LOCAL)
        with patch("discovery.socket.socket") as create:
            sock = create.return_value
            sock.recvfrom.side_effect = [(notice(), (NEW, 1990)),
                                         (notice(serial="OTHER0000"), (NEW, 2021)),
                                         BlockingIOError(), BlockingIOError()]
            self.assertEqual(read("192.168.1.10"), {"TEST0000a": {NEW}})
            self.assertEqual(create.call_count, 2)
            self.assertEqual(read(None), {})
            self.assertTrue(sock.close.called)
            sock.recvfrom.side_effect = BlockingIOError()
            self.assertEqual(read("192.168.1.11"), {})
            self.assertEqual(create.call_count, 4)
            self.assertIn(socket.inet_aton("192.168.1.11"), sock.setsockopt.call_args.args[-1])
            reader.close()

    @patch("discovery.subprocess.run")
    def test_only_resolve_known_local_ipp_service(self, run):
        def result(out):
            return subprocess.CompletedProcess([], 0, stdout=out)
        run.side_effect = [
            result(f"ALPHA.local.|631|{UID.upper()}\nother.local|631|{OTHER}\n"
                   f"elsewhere.example.org|631|{UID}\n-x.local|631|{UID}\n"
                   f"wrong.local|995|{UID}\nthis;command.local|631|{UID}\n"),
            result(f"{NEW} STREAM alpha.local\n{NEW} DGRAM\n"),
        ]
        self.assertEqual(ipp_hosts({UID}), {UID: {NEW}})
        self.assertEqual(run.call_args.args[0], ["/usr/bin/getent", "ahostsv4", "alpha.local"])
        for val in [None, "", "0"*32, "F"*32, "123", "{"+UID+"}"]:
            self.assertIsNone(printer_uuid(val))
        self.assertEqual(printer_uuid("URN:UUID:" + UID.upper()), UID)
        self.assertEqual(printer_uuid(UID.replace("-", "")), UID)

    def test_uuid_mismatch_or_loss_blocks_foreign_history(self):
        printer = Photo(photo() | {"ipp_uuid": UID})
        output = "printer-device-id (text) = MFG:Princiao;MDL:Smart 2 Pro;\nprinter-state (enum) = idle\n"
        for value, expected in [(OTHER, False), ("", False), (UID, True)]:
            printer.ending.clear()
            with (patch("photo.subprocess.run") as run,
                  patch("photo.query_jobs", return_value=[]) as query,
                  patch.object(printer.ending, "wait", side_effect=lambda _: printer.ending.set())):
                run.return_value.stdout = output + f"printer-uuid (uri) = urn:uuid:{value}\n"
                printer.poll()
                self.assertEqual(printer.snapshot()["online"], expected)
                self.assertEqual(query.called, expected)
                self.assertNotIn(UID, str(printer.snapshot()))

    def test_no_partial_swap_or_target_collision(self):
        rows = [bambu(), bambu("b", NEW), bambu("c", "192.168.1.103")]
        self.assertEqual(free_moves(rows, {"a": NEW}), {})
        self.assertEqual(free_moves(rows, {"a": NEW, "b": rows[2]["host"]}), {})
        self.assertEqual(free_moves(rows, {"a": NEW, "b": OLD, "c": OLD}), {})
        swap = {"a": NEW, "b": OLD}
        self.assertEqual(free_moves(rows, swap), swap)

    @patch("nodes.socket.gethostname", return_value="lab-node")
    def test_lan_url_only_on_private_configured_node(self, _):
        identity = nodes.initialize(None, None)
        def describe(hosts, private=True):
            return nodes.describe(identity, dict(interface="eth0", devices=[], hosts=hosts),
                dict(devices=[], timestamp=1, system={}), {}, "v", LOCAL, None,
                demo=False, private=private, online=True, port=8180)
        self.assertNotIn("network", describe(["lab-node.local"], False))
        self.assertNotIn("dashboardUrl", describe(["other.local"])["network"])
        self.assertEqual(describe(["lab-node.local"])["network"]["dashboardUrl"],
                         "http://lab-node.local:8180/")


class Device:
    def __init__(self, row, online=False, verified=True):
        self.info = dict(id=row["id"], name=row["name"])
        self.host = row["host"]
        self.lock = threading.Lock()
        self.events = SimpleNamespace(terminal=None)
        self.connected = self.online = online
        self.client = SimpleNamespace(verified=verified)
        self.ipp_uuid = row.get("ipp_uuid")
        self.start = Mock()
        self.stop = Mock()

    def snapshot(self):
        return dict(online=self.online)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "config.json"

    def setup_devices(self, *rows, live=None):
        self.config = dict(lan=LAN, interface="eth0", devices=list(rows))
        self.live = [Device(row) for row in rows] if live is None else live
        self.admin = management(self.config, self.live, self.root, 8081)
        self.recovery = self.admin.state.recovery
        self.recovery.local = lambda: LOCAL
        self.recovery.announcements.read = Mock(return_value={})
        self.recovery.announcements.sockets = [True]
        self.client = self.enterContext(TestClient(self.admin, base_url=BASE,
                                                  client=("127.0.0.1", 4000)))

    def records(self):
        return self.client.get("/manage/devices").json()

    def change(self, action, **data):
        return self.client.post("/manage/" + action, json={"version": self.records()["version"], **data},
                                headers={"origin": BASE, "x-labtender": "manage"})

    def step(self, hits=None):
        if hits is not None:
            self.recovery.announcements.read.return_value = hits
        asyncio.run(self.recovery.step())

    @patch("recovery.adapter")
    def test_verified_swap_preserves_identity_and_rejects_stale_post(self, build):
        a, b = bambu(), bambu("b", NEW)
        self.setup_devices(a, b)
        original = self.live.copy()
        original[0].events.terminal = dict(state="CANCELLED")
        before = self.records()
        build.side_effect = lambda row, *_: Device(row, online=True)
        self.recovery.announcements.read.return_value = {a["serial"]: {NEW}, b["serial"]: {OLD}}

        async def swap():
            await self.recovery.step()
            # Check before asyncio.run shuts down the loop and cancels pending work.
            for device in original:
                device.stop.assert_called_once()

        asyncio.run(swap())
        self.assertEqual([p.host for p in self.live], [NEW, OLD])
        self.assertEqual(self.live[0].events.terminal, original[0].events.terminal)
        rows = json.loads(self.path.read_text())["devices"]
        self.assertEqual(rows, [a | dict(host=NEW, previous_host=OLD),
                                b | dict(host=OLD, previous_host=NEW)])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        after = self.records()
        self.assertNotIn(a["code"], str(after))
        self.assertEqual(after["devices"][0]["address"], dict(mode="auto", previous=OLD))
        self.assertNotEqual(before["version"], after["version"])
        self.assertEqual(before["editVersion"], after["editVersion"])
        self.assertEqual(self.change("save", id="a", host=OLD, version=before["version"]).status_code, 409)

    @patch("recovery.adapter")
    def test_no_guessing_or_overwriting_an_existing_address(self, build):
        a, b = bambu(), bambu("b", NEW) | {"enabled": False}
        self.setup_devices(a, b, live=[Device(a)])
        for host in [NEW, *LOCAL, "8.8.8.8", "192.168.2.1", OLD]:
            self.step({a["serial"]: {host}, b["serial"]: {OLD}})
        self.step({a["serial"]: {NEW, "192.168.1.103"}})
        self.assertEqual(self.records()["devices"][0]["address"]["status"], "conflict")
        self.live[0].online = True
        self.step({a["serial"]: {"192.168.1.105"}})
        build.assert_not_called()
        self.assertFalse(self.path.exists())

    @patch("recovery.adapter")
    def test_unverified_identity_is_stopped_and_rate_limited(self, build):
        row = bambu()
        self.setup_devices(row)
        bad = build.return_value = Device(row, online=True, verified=False)
        self.step({row["serial"]: {NEW}})
        bad.stop.assert_called_once()
        self.step()
        self.assertEqual(build.call_count, 1)
        self.assertEqual(self.records()["devices"][0]["address"]["status"], "failed")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.live[0].host, OLD)

    @patch("recovery.adapter")
    def test_recheck_offline_and_manual_edits_before_commit(self, build):
        for event in ("online", "edited", "moved", "removed"):
            row = bambu()
            self.setup_devices(row)
            probe = Device(row, online=True)
            build.return_value = probe
            def interrupt():
                if event == "online":
                    self.live[0].online = True
                elif event == "edited":
                    self.config["devices"] = [row | dict(name="New name")]
                elif event == "moved":
                    self.recovery.local = lambda: {}
                else:
                    self.live.clear()
            probe.start.side_effect = interrupt
            self.step({row["serial"]: {NEW}})
            probe.stop.assert_called_once()
            self.assertFalse(self.path.exists())

    @patch("recovery.adapter")
    def test_manual_config_file_edits_win_over_background_changes(self, build):
        row = bambu()
        self.setup_devices(row)
        edited = self.config | dict(devices=[row | dict(name="Edited outside the dashboard")])
        self.path.write_text(json.dumps(edited))
        build.return_value = Device(row, online=True)
        self.step({row["serial"]: {NEW}})
        self.assertEqual(json.loads(self.path.read_text()), edited)
        self.assertEqual(self.live[0].host, OLD)
        build.return_value.stop.assert_called_once()

    @patch("admin.persist", side_effect=OSError("disk"))
    @patch("recovery.adapter")
    def test_write_failure_keeps_old_device(self, build, save):
        row = bambu()
        self.setup_devices(row)
        old = self.live[0]
        build.return_value = Device(row, online=True)
        self.step({row["serial"]: {NEW}})
        self.assertIs(self.live[0], old)
        old.stop.assert_not_called()
        build.return_value.stop.assert_called_once()
        self.assertEqual(self.config["devices"][0]["host"], OLD)
        self.assertEqual(self.records()["devices"][0]["address"]["status"], "saveError")

    @patch("recovery.ipp_hosts", return_value={UID: {NEW}})
    @patch("recovery.adapter")
    def test_ipp_first_contact_private_pin_and_new_address(self, build, find):
        row = photo()
        self.setup_devices(row)
        self.live[0].online = True
        self.live[0].ipp_uuid = UID
        self.step()
        find.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["devices"][0]["ipp_uuid"], UID)
        self.assertNotIn(UID, str(self.records()))
        self.live[0].online = False
        build.side_effect = lambda r, *_: Device(r, online=True)
        self.step()
        find.assert_called_once_with({UID})
        self.assertEqual(build.call_args.args[0]["ipp_uuid"], UID)
        self.assertEqual(self.live[0].host, NEW)
        self.assertEqual(self.config["devices"][0]["ipp_uuid"], UID)

    @patch("recovery.ipp_hosts", side_effect=subprocess.TimeoutExpired("ippfind", 7))
    def test_ipp_no_uuid_or_discovery_timeout(self, find):
        self.setup_devices(photo())
        self.step()
        find.assert_not_called()
        self.assertEqual(self.records()["devices"][0]["address"]["mode"], "manual")
        self.setup_devices(photo() | dict(ipp_uuid=UID))
        self.step()
        self.step()
        find.assert_called_once()
        self.assertEqual(self.records()["devices"][0]["address"]["status"], "unavailable")

    def setup_mill(self):
        row = dict(id="mill", name="Mill", templateId="makera-cnc", host=OLD)
        self.mill = CNC(row)
        self.setup_devices(row, live=[self.mill])
        clock = self.enterContext(patch("cnc.time"))
        clock.time.side_effect = time.time
        self.tick = 100
        clock.monotonic.side_effect = lambda: self.tick

    def signal(self, host, name="Mill"):
        self.mill.accept(f"{name},{host},2222,0,Idle".encode(), host)
        self.tick += 1

    def test_cnc_requires_repeated_unique_fresh_name(self):
        self.setup_mill()
        def hint():
            return self.records()["devices"][0]["address"]
        self.signal(NEW, "Other")
        self.signal(NEW)
        self.assertEqual(hint(), {"mode": "confirm"})
        self.signal(NEW)
        self.assertEqual(hint()["suggested"], NEW)
        self.step()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.mill.snapshot()["online"])
        self.assertEqual(self.change("confirm-address", id="mill", host="192.168.1.105").status_code, 409)
        self.signal("192.168.1.105")
        self.assertEqual(hint()["status"], "conflict")
        self.tick += 20
        self.assertEqual(self.change("confirm-address", id="mill", host=NEW).status_code, 409)
        self.assertFalse(self.path.exists())

    def test_cnc_pins_reported_name_not_display_alias(self):
        self.setup_mill()
        self.signal(OLD, "Workshop")
        self.step()
        self.assertEqual(json.loads(self.path.read_text())["devices"][0]["broadcast_name"], "Workshop")
        self.assertNotIn("Workshop", str(self.records()))
        self.mill.latest = (time.time() - 20, "Idle")
        self.signal(OLD, "Other")
        self.assertFalse(self.mill.snapshot()["online"])
        self.signal(NEW, "Workshop")
        self.signal(NEW, "Workshop")
        self.assertEqual(self.records()["devices"][0]["address"]["suggested"], NEW)

    @patch("admin.adapter")
    def test_cnc_explicit_confirmation_fresh_broadcast_only(self, build):
        self.setup_mill()
        self.signal(NEW)
        self.signal(NEW)
        def replacement(row, *_):
            device = CNC(row)
            self.assertEqual(device.broadcast_name, "Mill")
            device.start = lambda: device.accept(f"Mill,{NEW},2222,0,Idle".encode(), NEW)
            device.stop = Mock()
            return device
        build.side_effect = replacement
        self.mill.stop = Mock()
        for other in (dict(name="Oops"), dict(nodeId="foreign")):
            self.assertIn(self.change("confirm-address", id="mill", host=NEW, **other).status_code, (403, 409))
        build.assert_not_called()
        self.assertEqual(self.change("confirm-address", id="mill", host=NEW).status_code, 200)
        row = json.loads(self.path.read_text())["devices"][0]
        self.assertEqual((row["id"], row["host"], row["previous_host"]), ("mill", NEW, OLD))
        self.assertTrue(self.live[0].snapshot()["online"])
