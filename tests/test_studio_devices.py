"""Use fake physical transports only. The two hosts share no folders or keys."""
import asyncio
import dataclasses
import json
import time
from unittest.mock import patch

from device_adapters import DRIVERS
from jobs import CurrentJob
from shared_devices import fingerprint
from test_reprint import fake_printer
from test_studio_center import Lab
import test_membership as membership


def hardware(key="test", serial="ISOLATED01", ip="192.168.30.12", code="Qa-00001"):
    return dict(id=key, host=ip, serial=serial, code=code, templateId="bambu-a1",
                name="A1", model="A1", enabled=True)


def virtual(row, spec=None, home=None, lan=None):
    p = fake_printer()
    p.job = CurrentJob()
    p.info.update(id=row["id"], name=row["name"], kind="3d")
    p.host, p.code = row["host"], row["code"]
    p.client.serial = row["serial"]
    p.client.chain = [b"certificate/" + row["serial"].encode()]
    p.start = p.stop = lambda: None
    p.requested = time.time()
    return p


class StudioLab(Lab):
    async def devices(self):
        a, b, c = await self.start()
        self.row = hardware()
        self.primary = virtual(self.row)
        a.config["devices"] = [self.row | {"secret": "never-copy", "bed_photo_opt_in": "private"}]
        a.printers[:] = [self.primary]
        self.key = fingerprint(self.row)
        for n in (b, c):
            n.printers.clear()
        await a.devices.tick()
        self.assertIn(self.key, a.state.devices)
        self.enable_lan(b)
        self.actual = dict(self.row)
        self.stale, self.trusted = False, True

        async def inspect(device, camera):
            device.connected = device.host == self.actual["host"] and device.code == self.actual["code"]
            device.client.verified = self.trusted
            device.client.chain = [b"certificate/" + self.actual["serial"].encode()]
            if self.stale:
                device.state_updated -= 90
            return dict(identity=self.trusted, mqtt=device.connected, telemetry=True)
        self.enterContext(patch("studio_devices.adapter", virtual))
        self.enterContext(patch.dict(DRIVERS, bambu=dataclasses.replace(DRIVERS["bambu"], inspect=inspect)))
        await b.devices.tick()
        await c.devices.tick()
        self.assertIn(self.key, b.devices.dynamic)
        self.assertNotIn(self.key, c.devices.dynamic)
        return a, b, c

    def enable_lan(self, node):
        self.enterContext(patch.object(node.devices, "allowed", side_effect=lambda host:
                          "192.168.30.0/24" if host.startswith("192.168.30.") else None))
        self.enterContext(patch.object(node.devices.announcements, "read", return_value={}))


class TestDevices(StudioLab):
    async def test_explicit_edit_of_verified_backup_survives_source_loss_without_automatic_reversion(self):
        from device_templates import catalog
        a, b, c = await self.devices()
        for name in "bc":
            self.wire(name, "bc")
        self.wire("a", "a")
        b.devices.detach(self.key)
        backup = dict(self.row, id="backup", host="192.168.30.61")
        b.config.update(devices=[backup], lan="192.168.30.0/24")
        p = virtual(backup)
        b.printers[:] = [p]
        await b.devices.tick()
        self.assertEqual(b.state.devices[self.key]["source"], a.me)
        async with self.hosts["b"].browser() as client:
            form = (await client.get("/manage/devices")).json()
            data = dict(version=form["version"], id=backup["id"], name="Workshop",
                        studioRevision=form["devices"][0]["studioRevision"])
            self.assertEqual((await client.post("/manage/save", json=dict(data, studioRevision=0))).status_code, 409)
            response = await client.post("/manage/save", json=data)
            self.assertEqual(response.status_code, 200, response.text)
        row = c.devices.profile(self.key)["row"]
        self.assertEqual((row["name"], row["host"]), ("Workshop", backup["host"]))
        self.assertEqual(c.state.devices[self.key]["aliases"], {a.me: "test", b.me: "backup"})
        for peer in "abc":
            self.wire(peer, "abc")
        await self.poll("abc")
        await self.converge()
        self.assertEqual(a.state.head, b.state.head)
        self.assertEqual(a.state.devices[self.key]["source"], b.me)
        await a.devices.tick()
        self.assertEqual(a.devices.profile(self.key)["row"], row)
        old = a.state.devices[self.key]
        self.primary.client.chain = [b"unapproved-pin"]
        with self.assertRaises(ValueError):
            await a.devices.publish(self.row, self.primary, catalog(a.config)[self.row["templateId"]],
                                    expected_revision=old["revision"])
        self.assertEqual(a.state.devices[self.key], old)

    async def test_remote_rotation_binds_a_single_verified_path_and_does_not_replay(self):
        a, b, c = await self.devices()
        await c.revoke(a.me)
        self.actual.update(host="192.168.30.51", code="Qa-00006")
        b.devices.announcements.read.return_value = {self.row["serial"]: {self.actual["host"]}}
        self.enterContext(patch.object(c.devices, "allowed", return_value=None))
        request = dict(physical=self.key, revision=1, code=self.actual["code"])
        trace = []
        call = c.call
        async def record(who, method, body, **options):
            if method in ("rotation-path", "rotate-profile"):
                trace.append((who, method, "code" in body))
            return await call(who, method, body, **options)
        async with self.hosts["c"].browser() as client:
            with patch.object(c, "call", record):
                url = "/manage/studio/rotate"
                response = await client.post(url, json=request)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual((await client.post(url, json=request)).status_code, 409)
        self.assertEqual(trace, [(b.me, "rotation-path", False), (b.me, "rotate-profile", True)])
        self.assertEqual(b.state.devices[self.key], c.state.devices[self.key])
        self.assertEqual(c.devices.profile(self.key)["row"]["host"], self.actual["host"])
        self.assertNotIn(self.actual["code"], json.dumps(c.diagnostics()))
        self.assertFalse(c.peer(a.me))

    async def test_profile_private_restart_without_source(self):
        a, b, c = await self.devices()
        self.assertEqual(b.devices.verify(b.printers[0]), self.key)
        self.assertEqual(len({n.me for n in (a, b, c)}), 3)
        self.assertNotIn(self.row["code"], json.dumps(b.diagnostics()))
        self.assertNotIn("secret", b.devices.profile(self.key)["row"])
        self.assertNotIn("bed_photo_opt_in", b.devices.profile(self.key)["row"])
        self.assertNotIn(self.row["code"], json.dumps(b.config))
        for path in b.vault.root.glob("*.sqlite3*"):
            self.assertNotIn(self.row["code"].encode(), path.read_bytes())
        a.disconnect()
        b.disconnect()
        b = membership.reboot(self, "b").center
        b.printers.clear()
        self.enable_lan(b)
        self.wire("b", "bc")
        self.wire("c", "bc")
        await self.poll("bc")
        await b.tick()
        self.assertTrue(b.ready())
        self.assertEqual(b.devices.verify(b.printers[0]), self.key)
        self.assertFalse(c.printers)

    async def test_bad_credentials_stale_and_new_address(self):
        a, b, c = await self.devices()
        d = b.devices
        d.detach(self.key)
        for field, value in (("serial", "DIFFERENT-ID"), ("host", "192.168.30.11"), ("code", "wrongkey")):
            self.actual[field] = value
            d.next_probe.clear()
            await d.tick()
            self.assertFalse(d.dynamic)
            self.actual[field] = self.row[field]
        self.trusted = False
        d.next_probe.clear()
        await d.tick()
        self.assertFalse(d.dynamic)
        self.trusted, self.stale = True, True
        d.next_probe.clear()
        await d.tick()
        self.assertFalse(d.dynamic)
        self.stale = False
        self.actual["host"] = "192.168.30.66"
        d.announcements.read.return_value = {self.row["serial"]: {self.actual["host"]}}
        d.next_probe.clear()
        await d.tick()
        self.assertEqual(d.dynamic[self.key].host, self.actual["host"])
        self.assertIsNone(c.devices.allowed("127.0.0.1"))

    async def test_independent_verification_and_delayed_revoke(self):
        a, b, c = await self.devices()
        row = hardware("later", "ISOLATED02", "192.168.30.16")
        a.config["devices"].append(row)
        a.printers.append(virtual(row))
        await a.devices.tick()
        slow, release, other = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def inspect(printer, camera):
            if printer.host == self.row["host"]:
                slow.set()
                await release.wait()
            return dict(identity=True, mqtt=True, telemetry=True)
        b.devices.detach(self.key)
        b.devices.next_probe.clear()
        real = b.devices.backup
        async def resumed(key, body, hits):
            await real(key, body, hits)
            if key == fingerprint(row):
                other.set()
        with patch.dict(DRIVERS, bambu=dataclasses.replace(DRIVERS["bambu"], inspect=inspect)), \
                patch.object(b.devices, "backup", resumed):
            step = asyncio.create_task(b.devices.tick())
            try:
                await asyncio.wait_for(slow.wait(), 2)
                await asyncio.wait_for(other.wait(), 2)
                self.assertEqual(set(b.devices.dynamic), {fingerprint(row)})
                self.assertFalse(await b.devices.probe(self.key, b.devices.profile(self.key), self.row["host"]))
                await b.revoke(a.me)
                self.assertFalse(b.devices.dynamic)
            finally:
                release.set()
                await step
        self.assertFalse(b.devices.dynamic)
        self.assertFalse(b.printers)
        self.assertFalse(b.devices.probing)

    async def test_rotation_after_dhcp_move_overlays_existing_binding_in_memory_only(self):
        a, b, c = await self.devices()
        self.enable_lan(a)
        await b.revoke(c.me)
        old = dict(self.row)
        self.actual.update(host="192.168.30.56", code="Qa-00003")
        packet = {self.row["serial"]: {self.actual["host"]}}
        b.devices.announcements.read.return_value = packet
        a.devices.announcements.read.return_value = packet
        row = dict(id=old["id"], updated=time.time(), state="IDLE", online=True, canReprint=True)
        self.assertFalse(a.devices.observations([row])[0]["online"])
        async with self.hosts["b"].browser() as client:
            data = dict(physical=self.key, revision=1, code=self.actual["code"])
            path = "/manage/studio/rotate"
            packet[old["serial"]].add("192.168.30.55")
            self.assertEqual((await client.post(path, json=data)).status_code, 409)
            packet[old["serial"]].remove("192.168.30.55")
            res = await client.post(path, json=data)
            self.assertEqual(res.status_code, 200, res.text)
        await self.converge("ab", 1)
        self.assertFalse(a.devices.observations([row])[0]["online"])
        await a.devices.tick()
        self.assertEqual(a.devices.profile(self.key)["row"]["host"], self.actual["host"])
        self.assertEqual(a.devices.verify(a.printers[0]), self.key)
        self.assertEqual(a.printers[0].info["id"], old["id"])
        self.assertTrue(a.printers[0].studio_overlay)
        self.assertEqual(a.devices.observations([row])[0]["studioRevision"], 2)
        self.assertNotIn(self.actual["code"], json.dumps(a.config))
        await a.devices.tick()
        self.assertEqual(len(a.printers), 1)
        self.assertEqual(a.printers[0].code, self.actual["code"])
        a.devices.stop()
        self.assertEqual(a.printers, [self.primary])

    async def test_revocation_quarantine_and_future_devices(self):
        a, b, c = await self.devices()
        row = hardware("later", "ISOLATED02", "192.168.30.16")
        a.config["devices"].append(row)
        a.printers.append(virtual(row))
        await a.devices.tick()
        await c.devices.tick()
        self.assertEqual(c.devices.profile(fingerprint(row))["row"]["code"], row["code"])
        await b.revoke(a.me)
        self.assertFalse(b.devices.dynamic)
        self.assertFalse(b.devices.profile(self.key))
        self.assertTrue(c.state.devices[self.key]["rotate"])
        aliases = dict(c.state.devices[self.key]["aliases"])
        async with self.hosts["b"].browser() as client:
            data = dict(physical=self.key, revision=1, code=self.row["code"])
            path = "/manage/studio/rotate"
            self.assertEqual((await client.post(path, json=data)).status_code, 409)
            self.actual["code"] = "Qa-00002"
            res = await client.post(path, json=dict(data, code=self.actual["code"]))
            self.assertEqual(res.status_code, 200, res.text)
        await c.devices.tick()
        self.assertEqual(c.devices.profile(self.key)["row"]["code"], self.actual["code"])
        self.assertEqual(c.state.devices[self.key]["aliases"], aliases)
        self.assertEqual(c.state.devices[self.key]["source"], b.me)
        self.assertFalse(c.peer(a.me))
