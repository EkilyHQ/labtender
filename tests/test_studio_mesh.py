"""Isolated ASGI and loopback TLS, temporary queue databases and mock printer clients."""

import hashlib
import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

import httpx
from fastapi import HTTPException

import mesh
import shared_devices
import studio_mesh as studio
from test_mesh import Host, choice
from test_new_jobs import sliced

LIVE = "/api/v1/devices/test/live"
SPEED = "/manage/speed"
LEVEL = dict(id="test", jobId="job", level=3, previous=2)


def running(printer):
    printer.data.update(gcode_state="RUNNING", subtask_name="demo", spd_lvl=2)
    printer.switch_next = {}
    printer.job = SimpleNamespace(token="job", identity=("demo", 1, printer.job_generation, None))


class StudioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hosts = {}
        for i, letter in enumerate("abcd", 1):
            address = mesh.Machine(letter, str(i), f"100.64.0.{i}", ("Mac", "Pi", "Desk", "Laptop")[i - 1])
            folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
            h = self.hosts[letter] = Host(folder, address, letter)
            self.addCleanup(h.db.db.close)
            self.addAsyncCleanup(h.room.files.close)
        self.mac, self.pi, self.desk, self.laptop = self.hosts.values()
        ips = {h.host.ip: h for h in self.hosts.values()}
        for key, h in self.hosts.items():

            async def asgi(scope, receive, send):
                dest = ips[scope["server"][0]]
                await dest.inbound(scope, receive, send)

            h.room.transport = httpx.ASGITransport(app=asgi, client=(h.host.ip, 54321))
            h.room.update(h.host, {k: h2.host for k, h2 in self.hosts.items() if k != key})
            h.room.change(dict(action="enable"))
        await self.pair("ab", "bc", "bd")

    async def pair(self, *edges):
        for edge in edges:
            for key, pk in (edge, edge[::-1]):
                room = self.hosts[key].room
                if pk in room.links:
                    continue
                await room.probe(self.hosts[pk].host)
                row = next(item for item in room.status(False)["peers"] if item["id"] == pk)
                room.change(choice(row))
        await self.poll()

    async def poll(self, turns=3):
        for _ in range(turns):
            for h in self.hosts.values():
                for pk in h.room.links:
                    await h.room.pull(pk)

    def remove(self, edge):
        room = self.hosts[edge[0]].room
        row = next(p for p in room.status(False)["peers"] if p["id"] == edge[1])
        room.change(choice(row, "remove"))

    async def test_secondary_adjacency_and_physical_alias(self):
        await self.pair("cd")
        room = self.mac.room
        ends = {self.desk.local["nodeId"], self.laptop.local["nodeId"]}
        def linked():
            return any({e["from"], e["to"]} == ends and e["online"]
                       for e in room.topology()["edges"])
        self.assertTrue(linked())
        for node in ends:
            room.studio.learned["b"][node].rows[0]["physical"] = "7" * 64
        rows = [p["devices"][0] for p in room.topology()["peers"] if p["node"] in ends]
        self.assertEqual(sum("sameAs" in d for d in rows), 1)
        self.assertNotIn("7" * 64, str(rows))
        for node in ends:
            for edge in room.studio.learned["b"][node].neighbors:
                edge["seal"] = "8" * 64
        self.assertFalse(linked())
        await self.poll()
        self.assertTrue(linked())
        room.studio.receive("b", {})
        self.assertFalse(linked())

    async def shortcuts(self):
        import lan_mesh, hashlib
        for h in (self.mac, self.desk):
            r = h.room
            r.state["lan"] = True
            r.direct = lan_mesh.Direct(r, {}, h.inbound)
            _, r.direct.der = lan_mesh.credentials()
            r.direct.pin = hashlib.sha256(r.direct.der).hexdigest()
            r.direct.alive = True
            r.direct.overlay = h.host.ip
        await self.poll()
        for h in (self.mac, self.desk):
            h.room.discover_shortcuts(lambda *_: None)
        for h, other in ((self.mac, self.desk), (self.desk, self.mac)):
            channel = h.room.shortcuts[other.local["nodeId"]]
            channel.transport = httpx.ASGITransport(app=other.room.direct.incoming, client=(h.host.ip, 54321))
            await channel.refresh()
            self.assertTrue(channel.connected(channel.pk))
        return self.mac.room.shortcuts[self.desk.local["nodeId"]]

    async def test_forwarded_age_uses_source_frame_and_survives_repeated_gateway_adverts(self):
        mac, pi, node = self.mac.room, self.pi.room, self.desk.local["nodeId"]
        def row():
            return next(r for r in mac.devices(dashboard=True) if r["meshNode"] == node)
        now = time.time()
        with patch.object(studio.time, "time", return_value=now):
            pi.snapshots["c"][0].update(online=True, updated=now+.02, state="IDLE",
                                        studioRevision=1, canReprint=True, jobId="abc")
            pi.quality["c"] = dict(stamp=now+.04, received=now, seen=time.monotonic(), delay=0, gaps=0)
            ad = pi.studio.advertise("a")
            mac.studio.receive("b", ad)
            adjusted = row()
            self.assertAlmostEqual(adjusted["updated"], now-.02, places=5)
            self.assertFalse(adjusted["canReprint"])
            self.assertIsNone(adjusted["jobId"])
            self.assertEqual(pi.snapshots["c"][0]["updated"], now+.02)
            mac.studio.learned["b"][node].sample["seen"] -= 11
            mac.studio.receive("b", ad)
            self.assertGreaterEqual(row()["meshQuality"]["age"], 11)
            entry = next(i for i in ad["hosts"] if i["path"] == [node])
            entry["sample"] = dict(age=-1, at=now)
            mac.studio.receive("b", ad)
            self.assertTrue(row()["meshQuality"]["interrupted"])
            self.assertFalse(row()["online"] or row()["canReprint"])
            entry.pop("sample")
            mac.studio.receive("b", ad)
            self.assertEqual(row()["updated"], now+.02)

    async def test_shortcut_uses_its_own_clock_only(self):
        channel = await self.shortcuts()
        now = time.time()
        with patch.object(studio.time, "time", return_value=now):
            channel.snapshots[channel.pk][0].update(online=True, state="IDLE", updated=now+.01, studioRevision=1)
            channel.quality[channel.pk] = dict(stamp=now+.02, seen=time.monotonic(), received=now, delay=0, gaps=0)
            row = next(r for r in self.mac.room.devices(dashboard=True) if r["meshNode"] == channel.member.node)
            self.assertAlmostEqual(row["updated"], now-.01, places=5)
            self.assertFalse(row["canReprint"])

    async def test_dashboard_prefers_fresh_relay_while_shortcut_is_still_connected(self):
        channel = await self.shortcuts()
        mac, pi, node = self.mac.room, self.pi.room, channel.member.node
        now = time.time()
        channel.snapshots[channel.pk][0].update(online=True, state="IDLE", updated=now-11)
        channel.quality[channel.pk] = dict(stamp=now-11, seen=time.monotonic()-11, delay=0, gaps=0)
        pi.snapshots["c"][0].update(online=True, state="RUNNING", updated=now)
        pi.quality["c"] = dict(stamp=now, seen=time.monotonic(), delay=0, gaps=0)
        mac.studio.receive("b", pi.studio.advertise("a"))
        self.assertTrue(channel.connected(channel.pk))

        def row(dashboard):
            return next(r for r in mac.devices(dashboard=dashboard) if r["meshNode"] == node)

        shown = row(True)
        self.assertTrue(shown["online"])
        self.assertEqual(shown["state"], "RUNNING")
        self.assertEqual(shown["meshVia"], self.pi.local["nodeId"])
        self.assertFalse(row(False)["online"])
        self.assertIs(mac.fast(mac.members()[node].route), channel)
        self.assertEqual(channel.snapshots[channel.pk][0]["state"], "IDLE")
        mac.studio.learned["b"][node].sample["seen"] -= 11
        self.assertFalse(row(True)["online"])

    async def test_fast_fallback(self):
        channel = await self.shortcuts()
        mac, node = self.mac.room, self.desk.local["nodeId"]
        self.assertEqual(set(mac.links), {"b"})
        self.assertNotIn(self.laptop.local["nodeId"], mac.shortcuts)
        row = lambda: next(p for p in mac.topology()["peers"] if p["node"] == node)
        self.assertTrue(row()["automatic"])
        saved = channel.transport
        async with self.mac.browser() as ui:
            self.assertEqual((await ui.get(self.desk.base + LIVE)).content, b"test-camera")
            def down(req):
                raise httpx.ConnectError("offline")
            channel.transport = httpx.MockTransport(down)
            self.assertEqual((await ui.get(self.desk.base + LIVE)).content, b"test-camera")
            self.assertEqual(row()["via"], self.pi.local["nodeId"])
            channel.transport = saved
            await channel.refresh()
            self.assertTrue(row()["automatic"])
            mac.reachable.clear()
            self.assertEqual((await ui.get(self.desk.base + LIVE)).content, b"test-camera")
            channel.until = 0
            self.assertFalse(channel.authorized())

    async def test_shortcut_outage_does_not_drop_the_host_or_stop_discovery(self):
        channel = await self.shortcuts()
        mac, node = self.mac.room, self.desk.local["nodeId"]
        original, identity = channel.transport, channel.here
        channel.reachable.clear()  # No previous fresh reply to mask a cold poll failure.

        def unreachable(request):
            raise httpx.ConnectError("unreachable")

        channel.transport = httpx.MockTransport(unreachable)
        await channel.refresh()
        mac.discover_shortcuts(lambda *_: None)
        self.assertIs(channel.here, identity)
        self.assertFalse(channel.connected(channel.pk))
        self.assertTrue(mac.connected("b"))
        self.assertTrue(await mac.pull("b"))
        self.assertEqual(mac.members()[node].route.nodes[1], self.pi.local["nodeId"])
        async with self.mac.browser() as ui:
            self.assertEqual((await ui.get(self.desk.base + LIVE)).content, b"test-camera")
        channel.transport = original
        await channel.refresh()
        self.assertTrue(channel.connected(channel.pk))
        self.assertIs(mac.fast(mac.members()[node].route), channel)
        self.remove("ab")
        self.assertFalse(channel.authorized())

    async def test_shortcut_without_identity_is_discarded_before_next_poll(self):
        channel = await self.shortcuts()
        mac = self.mac.room
        channel.here = None
        self.assertFalse(channel.authorized())
        self.assertFalse(channel.connected(channel.pk))
        self.assertIsNone(channel.incoming_peer(SimpleNamespace(scope={"server": ("127.0.0.1", 18742)})))
        mac.discover_shortcuts(lambda *_: None)
        self.assertIsNot(mac.shortcuts.get(channel.member.node), channel)
        self.assertTrue(await mac.pull("b"))

    async def test_fast_removal(self):
        channel = await self.shortcuts()
        self.remove("ab")
        self.assertFalse(channel.authorized())
        self.assertFalse(channel.connected(channel.pk))
        self.assertEqual(self.mac.room.members(), {})

    async def test_fast_wrong_key(self):
        channel = await self.shortcuts()
        channel.links[channel.pk]["key"] = mesh.public(self.pi.room.key)
        self.assertFalse(await channel.check())
        self.assertFalse(channel.connected(channel.pk))


    async def test_current_name_survives_a_gateway_with_an_old_pairing_name(self):
        import peer_details

        # The gateway may be on 0.27.0 and still send the original pairing label.
        bridge, viewer = self.pi.room, self.mac.room
        node = self.desk.local["nodeId"]
        original = dict(bridge.links["c"])
        profile = dict(
            schema=1, nodeId=node, name="小娜", version="0.24.2",
            locationName="Lab", studioName="Test", updated=1700000000,
            system=dict.fromkeys(peer_details.METRICS, 8),
            hardware=dict(model=None, os="Windows", arch="amd64", cores=4),
            devices=dict.fromkeys(peer_details.COUNTS, 1), tailscale="",
            software=dict(phase="idle", latest=None, checked=0, supported=True,
                          auto=False, failed=False), sync={}, receipt={},
        )
        bridge.details["c"] = peer_details.project(profile, node)
        payload = bridge.studio.advertise("a")
        leaf = next(item for item in payload["hosts"] if item["path"] == [node])
        self.assertEqual(leaf["name"], "小娜")
        self.assertEqual(next(p["name"] for p in bridge.topology()["peers"] if p["node"] == node), "小娜")
        self.assertEqual(next(d["meshHost"] for d in bridge.devices() if d["meshNode"] == node), "小娜")
        leaf["name"] = "节点 01"
        for name in ("小娜", "切片机"):
            leaf["detail"]["name"] = name
            viewer.studio.receive("b", payload)
            remote = next(p for p in viewer.topology()["peers"] if p["node"] == node)
            self.assertEqual(remote["name"], name)
            self.assertEqual(remote["via"], self.pi.local["nodeId"])
            self.assertEqual(next(d["meshHost"] for d in viewer.devices() if d["meshNode"] == node), name)
        for bad in [None, dict(profile, nodeId="d" * 32), dict(profile, name=""),
                    dict(profile, name=" "), dict(profile, name="x" * 129), dict(profile, name="bad\nname")]:
            leaf["detail"] = bad
            viewer.studio.receive("b", payload)
            self.assertEqual(viewer.studio.indirect()[node].name, "节点 01")
        self.assertEqual(bridge.links["c"], original)
        self.assertEqual(list(viewer.links), ["b"])

    async def test_four_hosts_keep_owner_same_printer_ids_no_config(self):
        self.desk.extra.update(
            kind="3d",
            host="PRIVATE_ADDRESS",
            accessCode="PRIVATE_CODE",
            readings=dict(speed=dict(mode="标准", percent=100), serial="PRIVATE_SERIAL"),
            physical="a" * 64,
        )
        await self.poll()
        room = self.mac.room
        self.assertEqual(list(room.links), ["b"])
        self.assertEqual({h["name"] for h in room.shared_nodes()}, {"Pi", "Desk", "Laptop"})
        self.assertEqual({r["id"] for r in room.devices()}, {"@" + k * 32 + ":test" for k in "bcd"})
        [desk] = [d for d in room.devices() if d["meshHost"] == "Desk"]
        self.assertEqual(desk["meshVia"], "b" * 32)
        self.assertEqual(desk["readings"]["speed"]["percent"], 100)
        self.assertNotIn("PRIVATE", json.dumps(desk))
        self.assertEqual(room.studio.advertise("b")["hosts"], [])
        async with self.mac.browser() as client:
            status = (await client.get("/manage/nodes")).json()[0]["sharing"]
            self.assertEqual(len(status["peers"]), 3)
            child = next(row for row in status["peers"] if row["node"] == "c" * 32)
            self.assertEqual(child["path"], [k * 32 for k in "abc"])
            self.assertNotIn("seal", json.dumps(status))
            self.assertNotIn("PRIVATE", json.dumps(status))
            self.assertNotIn("studio", (await client.get(self.pi.base + mesh.OVERVIEW)).json())
            internal = self.pi.base + mesh.OVERVIEW + "?" + studio.QUERY
            self.assertEqual((await client.get(internal)).status_code, 404)
            self.assertEqual((await client.get(self.desk.base + mesh.OVERVIEW)).status_code, 404)
            live = await client.get(
                self.desk.base + LIVE, headers={"cookie": "ignored", "authorization": "ignored"}
            )
            self.assertEqual(live.content, b"test-camera")
            self.assertNotIn("x-lab-reply", live.headers)

    async def test_real_overview_limits_directory_to_signed_polls_and_joint_view_to_managers(self):
        with patch.dict("os.environ", LABTENDER_DEMO="1"):
            import app

        # Exercise the real dashboard serialization, not the test host stub.
        local = dict(id="test", nodeId="a" * 32, name="Local", kind="3d", errors=[], panels=[], online=True)
        sample = dict(devices=[local], timestamp=time.time())
        self.enterContext(patch.object(app, "sample", sample))
        self.enterContext(patch.object(app, "room", self.mac.room))
        self.enterContext(patch.object(app, "healthy", return_value=True))
        self.enterContext(patch.object(app, "config", {"lan_management": True}))

        client = httpx.ASGITransport(app=app.app, client=("127.0.0.1", 4242))
        async with httpx.AsyncClient(base_url="http://localhost:8080", transport=client) as browser:
            overall = (await browser.get(mesh.OVERVIEW + "?studio=1")).json()
            self.assertNotIn("studio", overall)
            self.assertEqual(len(overall["devices"]), 4)
            self.assertEqual({n["nodeId"] for n in overall["sharedNodes"]}, {c * 32 for c in "bcd"})
            app.config["lan_management"] = False
            self.assertEqual(len((await browser.get(mesh.OVERVIEW + "?studio=1")).json()["devices"]), 4)

        app.config["lan_management"] = True
        mcp = mesh.Request(
            {
                "type": "http",
                "client": ("127.0.0.1", 5000),
                "server": ("127.0.0.1", 8080),
                "headers": [(b"host", b"localhost:8080")],
                "labtender.mcp": True,
            }
        )
        with patch.object(app, "demo", False), patch.dict(app.identity, nodeId="a"*32, name="Mac"):
            self.assertEqual({d["id"] for d in app.dashboard_sample(mcp)["devices"]},
                             {"@" + k*32 + ":test" for k in "abcd"})
            with patch.dict(app.config, lan_management=False):
                self.assertEqual(app.dashboard_sample(mcp), sample)
        self.assertEqual(sample["devices"], [local])
        self.enterContext(patch.object(self.mac, "dashboard", app.app))
        self.assertTrue(await self.pi.room.pull("a"))
        self.assertEqual(self.pi.room.snapshots["a"][0]["name"], "Local")
        self.assertEqual(self.pi.room.studio.learned["a"], {})
        self.assertEqual(len(self.pi.room.snapshots["a"]), 1)

    async def test_controls_only_at_owner_no_invalid_or_duplicate_command(self):
        for h in self.hosts.values():
            running(h.printer)
        async with self.mac.browser() as ui:
            speed = self.desk.base + SPEED
            self.assertEqual((await ui.post(speed, json=LEVEL | {"previous": 1})).status_code, 409)
            self.assertEqual(
                (await ui.post(speed, json=LEVEL, headers={"origin": "http://example.org"})).status_code, 403
            )
            self.desk.printer.client.publish.assert_not_called()
            r = await ui.post(speed, json=LEVEL)
            self.assertEqual(r.status_code, 202, r.text)
            self.desk.printer.client.publish.assert_called_once()
            for h in (self.mac, self.pi, self.laptop):
                h.printer.client.publish.assert_not_called()

    async def test_queue_upload_preview_download_need_real_confirmation(self):
        async with self.mac.browser() as ui:
            base = self.laptop.base
            raw = sliced()
            upload = await ui.post(
                base + mesh.UPLOAD + "?device=test",
                content=raw,
                headers={
                    "content-type": "application/octet-stream",
                    "x-labtender-filename": quote("测试.3mf"),
                },
            )
            self.assertEqual(upload.status_code, 200, upload.text)
            self.assertEqual(upload.json()["sha256"], hashlib.sha256(raw).hexdigest())
            selection = dict(upload=upload.json()["upload"], device="test", plate=2)
            self.assertIn(b"G1 X1 E0.1", (await ui.post(base + "/manage/jobs/paths", json=selection)).content)
            queue = base + "/manage/reprint/queue"
            job = selection | dict(revision=0)
            queued = await ui.post(queue, json=job)
            self.assertEqual(queued.status_code, 200, queued.text)
            self.assertEqual((await ui.post(queue, json=job)).status_code, 409)
            saved = await ui.get(base + "/manage/files/queue/test/1/download")
            self.assertEqual(saved.content, raw)
            self.assertIn("attachment", saved.headers["content-disposition"])
            self.assertEqual(
                (await ui.post(base + "/manage/reprint/start", json={"confirmed": True})).status_code, 400
            )
            for h in (self.mac, self.pi, self.desk):
                self.assertFalse(h.db.print_queues(["test"]))
            for h in self.hosts.values():
                h.printer.client.publish.assert_not_called()
            await self.poll()
            row = next(r for r in self.mac.room.devices() if r["meshHost"] == "Laptop")
            self.assertEqual(row["printQueue"], queued.json())

    async def test_legacy_leaves_empty_host_and_legacy_gateway(self):
        self.laptop.empty = True
        self.laptop.legacy = self.desk.legacy = True
        await self.poll()
        hosts = {p["node"]: p for p in self.mac.room.topology()["peers"]}
        self.assertEqual(hosts["d" * 32]["devices"], [])
        self.assertTrue(hosts["d" * 32]["connected"])
        self.assertEqual(len(self.mac.room.devices()), 2)
        running(self.desk.printer)
        async with self.mac.browser() as ui:
            self.assertEqual((await ui.get(self.desk.base + LIVE)).content, b"test-camera")
            self.assertEqual((await ui.post(self.desk.base + SPEED, json=LEVEL)).status_code, 202)
            self.pi.legacy = True
            await self.poll()
            self.assertEqual(len(self.mac.room.devices()), 1)
            self.assertEqual((await ui.get(self.desk.base + LIVE)).status_code, 503)
            self.assertEqual((await ui.get(self.pi.base + LIVE)).status_code, 200)

    async def test_multiple_hops_loops_and_direct_preference(self):
        # Start with a different network (no earlier revoke or trust decision).
        for key, peer in ("bd", "db"):
            owner = self.hosts[key].room
            owner.links.pop(peer)
            owner.forget(peer)
        await self.pair("cd")
        running(self.laptop.printer)
        async with self.mac.browser() as ui:
            room = self.mac.room
            route = room.studio.indirect()["d" * 32].route
            self.assertEqual(route.nodes, tuple(k * 32 for k in "abcd"))
            self.assertEqual((await ui.get(self.laptop.base + LIVE)).content, b"test-camera")
            self.assertEqual((await ui.post(self.laptop.base + SPEED, json=LEVEL)).status_code, 202)
            self.laptop.printer.client.publish.assert_called_once()
            await self.pair("ac")
            await self.poll(4)
            self.assertEqual(len(room.devices()), 3)
            self.assertEqual(room.studio.indirect()["d" * 32].route.nodes, tuple(k * 32 for k in "acd"))
            self.assertIsNone(room.studio.gateway(route))
            await self.pair("ad")
            self.assertEqual(len(room.devices()), 3)
            self.assertFalse(room.studio.indirect())
            self.assertEqual((await ui.get(self.laptop.base + LIVE)).content, b"test-camera")
            self.remove("ad")
            await self.poll()
            self.assertFalse(room.studio.indirect())
            self.assertEqual((await ui.get(self.laptop.base + LIVE)).status_code, 503)
            self.assertIn("d" * 32, json.loads(room.path.read_bytes())["removed"])
            await self.pair("ad")
            self.assertNotIn("d" * 32, room.studio.blocked())

    async def test_revoke_and_link_outage_no_writes_or_automatic_retry(self):
        running(self.desk.printer)
        room = self.mac.room
        async with self.mac.browser() as ui:
            self.pi.room.reachable["c"] -= 30
            await room.pull("b")
            row = next(r for r in room.devices() if r["meshHost"] == "Desk")
            self.assertFalse(row["meshOnline"])
            self.assertIsNone(row["printQueue"])
            self.assertFalse(row["online"])
            self.assertEqual((await ui.post(self.desk.base + SPEED, json=LEVEL)).status_code, 503)
            await self.poll()
            self.assertEqual((await ui.get(self.desk.base + LIVE)).status_code, 200)
            # Remove the final hop between selection and the command preflight.
            self.remove("cb")
            # The bridge no longer vouches for the path when the last hop has revoked it.
            self.assertEqual((await ui.post(self.desk.base + SPEED, json=LEVEL)).status_code, 502)
            self.desk.printer.client.publish.assert_not_called()
            await self.poll()
            self.assertNotIn("c" * 32, room.studio.indirect())
            self.remove("ba")
            self.assertEqual((await ui.get(self.laptop.base + LIVE)).status_code, 502)
            self.assertFalse(await room.pull("b"))
            self.assertFalse(room.devices())

    async def test_signed_scope_path_tamper_replay_and_writes_do_not_escape_device_api(self):
        room = self.mac.room
        route = room.studio.indirect()["d" * 32].route
        routepath = route.encode(LIVE)
        async with self.pi.raw(self.mac.host.ip) as incoming, self.mac.browser() as ui:
            signed = room.sign("b", "GET", routepath)
            for forged in (
                routepath + "?cmd=1",
                replace(route, seal="e" * 64).encode(LIVE),
                replace(route, nodes=tuple(k * 32 for k in "abdcd")).encode(LIVE),
            ):
                self.assertEqual((await incoming.get(mesh.PREFIX + forged, headers=signed)).status_code, 403)
            replay = mesh.PREFIX + routepath
            self.assertEqual((await incoming.get(replay, headers=signed)).status_code, 200)
            self.assertEqual((await incoming.get(replay, headers=signed)).status_code, 403)
            wrong = replace(route, seal="e" * 64).encode(LIVE)
            self.assertEqual(
                (await incoming.get(mesh.PREFIX + wrong, headers=room.sign("b", "GET", wrong))).status_code,
                503,
            )
            fake = replace(route, nodes=tuple(k * 32 for k in "fabd")).encode(LIVE)
            self.assertEqual(
                (await incoming.get(mesh.PREFIX + fake, headers=room.sign("b", "GET", fake))).status_code, 403
            )
            for op in (
                mesh.BACKUP,
                mesh.TEMPLATES,
                "/manage/nodes",
                mesh.LOCAL_STAGE,
                mesh.DATASET,
                "/manage/mesh",
                "/manage/devices",
                "/api/v1/files",
                "/mcp",
                "/manage/software",
                "/manage/plugins",
                self.desk.base + LIVE,
                routepath,
            ):
                for method in ("GET", "POST"):
                    wire = route.encode(op)
                    signed = room.sign("b", method, wire)
                    res = await incoming.request(method, mesh.PREFIX + wire, headers=signed)
                    self.assertEqual(res.status_code, 403, op)
                    reply = await ui.request(
                        method, self.laptop.base + op, headers={"content-type": "application/json"}
                    )
                    self.assertEqual(reply.status_code, 404, op)
            for h in self.hosts.values():
                h.printer.client.publish.assert_not_called()

    async def test_lan_tls_viewer_to_simulated_tailnet_owner(self):
        import ipaddress
        import socket

        import lan_mesh
        from test_direct_mesh import Loopback

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with patch("lan_mesh.PORT", port):
            left, bridge = self.mac.room, self.pi.room
            for host in (self.mac, self.pi):
                direct = host.room.direct = Loopback(host.room, {}, host.inbound)
                direct.nics = [(ipaddress.ip_network("127.0.0.0/8"), "127.0.0.1")]
            left.direct.alive = True
            left.transport = None
            target = bridge.direct
            await target.open()
            try:
                route = lan_mesh.Route(
                    "127.0.0.1",
                    "127.0.0.1",
                    bridge.identity["nodeId"],
                    mesh.public(bridge.key),
                    target.pin,
                    lan_mesh.pinned(target.der),
                )
                await left.probe_direct(route)
                # The viewing Mac no longer has any native Tailscale interface.
                left.update(None, {})
                self.assertTrue(await left.pull("b"))
                status = left.topology()
                self.assertFalse(status["tailscale"])
                self.assertEqual(
                    {h["name"]: h["transport"] for h in status["peers"]},
                    {"Pi": "lan", "Desk": "tailscale", "Laptop": "tailscale"},
                )
                running(self.laptop.printer)
                async with self.mac.browser() as ui:
                    live = await ui.get(self.laptop.base + LIVE)
                    self.assertEqual(live.content, b"test-camera")
                    command = await ui.post(self.laptop.base + SPEED, json=LEVEL)
                    self.assertEqual(command.status_code, 202, command.text)
                    self.laptop.printer.client.publish.assert_called_once()
                    self.pi.printer.client.publish.assert_not_called()
                    self.mac.printer.client.publish.assert_not_called()
            finally:
                await target.close()

    async def test_file_library_stage_validates_hash_plate_and_destination(self):
        async with self.mac.browser() as ui:
            data = sliced()
            digest = hashlib.sha256(data).hexdigest()
            receipt = await ui.post(
                mesh.UPLOAD + "?device=test",
                content=data,
                headers={
                    "content-type": "application/octet-stream",
                    "x-labtender-filename": quote("desk.3mf"),
                },
            )
            self.assertEqual(receipt.status_code, 200, receipt.text)
            stage = dict(device="test", plate=2, node="c" * 32, sha256=digest)
            api = "/manage/files/stage"
            self.assertEqual((await ui.post(api, json=stage | {"sha256": "0" * 64})).status_code, 404)
            staged = await ui.post(api, json=stage)
            self.assertEqual(staged.status_code, 200, staged.text)
            self.assertEqual(staged.json()["sha256"], digest)
            self.assertIn(2, staged.json()["plates"])
            self.assertIsNotNone(self.desk.room.files.staged(digest, 2))
            self.assertIsNone(self.pi.room.files.staged(digest, 2))
            self.assertIsNone(self.laptop.room.files.staged(digest, 2))
            for h in self.hosts.values():
                self.assertFalse(h.db.print_queues(["test"]))
                h.printer.client.publish.assert_not_called()

    async def test_shared_physical_printer_lease_is_not_a_web_endpoint(self):
        config = dict(id="test", serial="one-physical-device")
        key = shared_devices.fingerprint(config)
        for host in (self.mac, self.desk, self.laptop):
            host.room.shared.config["devices"] = [config]
            host.extra.update(physical=key, kind="3d")
        await self.poll()
        room = self.mac.room
        rows = shared_devices.aggregate([dict(id="test", kind="3d")], room.devices(), {"test": key}, "Mac")
        self.assertEqual({d["host"] for d in rows[0]["connections"]}, {"Mac", "Desk", "Laptop"})
        self.assertEqual([d["alternateOf"] for d in rows if d.get("alternateOf")], ["test", "test"])
        self.assertNotIn(key, json.dumps(rows))
        lease = room.shared.lease("test")
        self.assertEqual(len(lease.peers), 2)
        await lease.check("reserve")
        with self.assertRaises(HTTPException):
            self.desk.room.shared.lease("test")
        await lease.check("check")
        await lease.close()
        self.assertFalse(self.desk.room.shared.holds)
        self.assertFalse(self.laptop.room.shared.holds)
        async with self.mac.browser() as ui:
            self.assertEqual((await ui.post(self.desk.base + mesh.START_LOCK, json={})).status_code, 404)
        await lease.check("reserve")
        room.reachable["b"] -= 30
        with self.assertRaises(HTTPException):
            await lease.check("check")
        for host in self.hosts.values():
            host.printer.client.publish.assert_not_called()

    async def test_preflight_bed_check_and_explicit_human_confirmation_at_owner(self):
        # Test ONLY fakes including the local camera, printer, storage and receipts.
        running(self.mac.printer)
        async with self.mac.browser() as ui, self.laptop.browser() as other:
            api = self.desk.base + "/manage/reprint/"
            preflight = await ui.post(api + "prepare", json={"device": "test", "record": 1})
            self.assertEqual(preflight.status_code, 200, preflight.text)
            token = preflight.json()["token"]
            self.assertIn(token, self.desk.admin.state.reprints.tickets)
            self.assertNotIn(token, self.pi.admin.state.reprints.tickets)
            bed = await ui.post(api + "bed", json={"token": token})
            self.assertEqual(bed.status_code, 200, bed.text)
            body = dict(token=token, check=bed.json()["check"], slots=[0, 2], cleared=True, confirmed=True)
            for key in ("confirmed", "cleared"):
                self.assertEqual((await ui.post(api + "start", json=body | {key: False})).status_code, 400)
            self.assertEqual((await ui.post(api + "start", json=body | {"check": "bad"})).status_code, 409)
            self.desk.printer.client.publish.assert_not_called()
            with (
                patch("jobs.upload_copy", return_value="unique.gcode.3mf") as upload,
                patch("reprint.Reprints.observe", return_value="accepted"),
            ):
                result = await ui.post(api + "start", json=body)
                self.assertEqual(result.status_code, 202, result.text)
                self.assertEqual((await other.post(api + "start", json=body)).status_code, 409)
                upload.assert_called_once()
            self.desk.printer.client.publish.assert_called_once()
            for h in (self.mac, self.pi, self.laptop):
                h.printer.client.publish.assert_not_called()

    async def test_conflicting_identities_and_invalid_announcements_fail_closed(self):
        room = self.mac.room
        # Two next hops announce the same destination. Never pick between
        # conflicting target keys, even if a path is shorter.
        await self.pair("ac", "cd")
        node = "d" * 32
        self.assertEqual(set(room.studio.indirect()), {node})
        original = room.studio.learned["c"][node]
        room.studio.learned["c"][node] = replace(original, route=replace(original.route, seal="1" * 64))
        self.assertNotIn(node, room.studio.indirect())
        self.assertIsNone(room.studio.gateway(original.route))
        incoming = self.pi.room.studio.advertise("a")
        row = next(r for r in incoming["hosts"] if r["path"][-1] == node)
        for invalid in (
            None,
            {"version": 2},
            {"version": True, "hosts": [row]},
            {"version": 1, "hosts": [row, row]},
            {"version": 1, "hosts": [row] * (studio.MAX_HOSTS + 1)},
            dict(incoming, padding="0" * studio.MAX_BYTES),
            {"version": 1, "hosts": [dict(row, path=["a" * 32, node])]},
            {"version": 1, "hosts": [dict(row, devices=[{"nodeId": "0" * 32}])]},
        ):
            room.studio.receive("b", invalid)
            self.assertEqual(room.studio.learned["b"], {})
        await self.poll()
        self.assertEqual(set(room.studio.indirect()), {node})
        self.desk.room.studio.receive("b", None)
        route = studio.Route(("d" * 32, "c" * 32, "b" * 32), studio.seal(self.desk.room.links["b"]))
        self.assertEqual(self.desk.room.hop(route, LIVE)[1], route.encode(LIVE))

    async def test_fast_no_command_retry_after_response_is_lost(self):
        channel = await self.shortcuts()
        running(self.desk.printer)
        sent = []
        original = channel.transport.handle_async_request

        async def disconnected(req):
            result = await original(req)
            if req.method == "POST" and req.url.path.endswith(SPEED):
                sent.append(req.url.path)
                await result.aclose()
                raise httpx.ReadError("lost after delivery")
            return result

        with patch.object(channel.transport, "handle_async_request", side_effect=disconnected):
            async with self.mac.browser() as ui:
                self.assertEqual((await ui.post(self.desk.base + SPEED, json=LEVEL)).status_code, 502)
        self.assertEqual(len(sent), 1)
        self.desk.printer.client.publish.assert_called_once()
        self.pi.printer.client.publish.assert_not_called()


    async def test_no_command_retry_after_response_is_lost(self):
        running(self.desk.printer)
        sent = []
        original = self.pi.room.transport.handle_async_request

        async def disconnected(req):
            result = await original(req)
            if req.method == "POST" and req.url.path.endswith(SPEED):
                sent.append(req.url.path)
                await result.aclose()
                raise httpx.ReadError("lost after delivery")
            return result

        with patch.object(self.pi.room.transport, "handle_async_request", side_effect=disconnected):
            async with self.mac.browser() as ui:
                self.assertEqual((await ui.post(self.desk.base + SPEED, json=LEVEL)).status_code, 502)
        self.assertEqual(len(sent), 1)
        self.desk.printer.client.publish.assert_called_once()
        self.pi.printer.client.publish.assert_not_called()


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_surge_is_display_only_and_expires(self):
        room = mesh.Mesh(None, {"nodeId": "a" * 32}, None)
        responses = [
            b'{"proxies":["NotAClient","Tailscale"]}',
            b'{"type":"Tailscale","tailscale":{"state":"ready"}}',
        ]
        with (
            patch("mesh.sys.platform", "darwin"),
            patch("mesh.Path.is_file", return_value=True),
            patch("mesh.subprocess.check_output", side_effect=responses) as call,
        ):
            await room.refresh_proxy()
            self.assertEqual(call.call_args.args[0][-2:], ["proxy-runtime-status", "Tailscale"])
        self.assertEqual(room.topology()["tailscaleProxy"], "Surge")
        self.assertFalse(room.available)
        self.assertFalse(room.status(False)["tailscale"])
        self.assertFalse(room.visible)
        self.assertIsNone(room.tail)
        room.update(mesh.Machine("a", "1", "100.64.0.1", "Mac"), {})
        self.assertIsNone(room.tailscale_proxy)
        room.update(None, {})
        room.surge_until = 0
        self.assertIsNone(room.tailscale_proxy)

    def test_proxy_absent_unready_or_wrong_type(self):
        with patch("mesh.sys.platform", "linux"), patch("mesh.subprocess.check_output") as query:
            self.assertFalse(mesh.surge_ready())
            query.assert_not_called()
        for status in (
            b"{}",
            b'{"type":"Tailscale","tailscale":{"state":"stopped"}}',
            b'{"type":"Direct","tailscale":{"state":"ready"}}',
            b"not JSON",
            OSError(),
        ):
            with (
                patch("mesh.sys.platform", "darwin"),
                patch("mesh.Path.is_file", return_value=True),
                patch("mesh.subprocess.check_output", side_effect=[b'{"proxies":["TS"]}', status]),
            ):
                self.assertFalse(mesh.surge_ready())

class BrandTests(unittest.IsolatedAsyncioTestCase):
    pair = StudioTests.pair
    poll = StudioTests.poll
    asyncSetUp = StudioTests.asyncSetUp
    async def test_spool_prices(self):
        path = "/manage/material-prices"
        a,b = "a"*24,"b"*24

        async def put(h, key, value, rev=""):
            async with h.browser() as c:
                return await c.post(path, json=dict(id=key, amount=value, revision=rev))

        one = (await put(self.mac,a,118.5)).json()
        self.assertEqual((await put(self.desk,b,90)).status_code,200)
        await self.poll()
        for h in self.hosts.values():
            self.assertEqual(h.room.prices.config["materialPrices"],{a:118.5,b:90})
        self.assertEqual((await put(self.pi,a,1)).status_code,409)
        # Two offline edits of the same roll converge deterministically.
        await put(self.laptop,a,124,one["revision"])
        await put(self.mac,a,128,one["revision"])
        await self.poll()
        chosen = self.pi.room.prices.price(a)
        self.assertIn(chosen["amount"], [124,128])
        for h in self.hosts.values():
            self.assertEqual(h.room.prices.price(a),chosen)
        # Keep a stale copy disconnected through deletion, then reconnect.
        self.pi.room.visible.pop("d")
        self.laptop.room.visible.pop("b")
        self.assertEqual((await put(self.mac,a,None,chosen["revision"])).status_code,200)
        await self.poll()
        self.assertIsNone(self.desk.room.prices.price(a)["amount"])
        self.assertEqual(self.laptop.room.prices.price(a),chosen)
        self.pi.room.visible["d"]=self.laptop.host
        self.laptop.room.visible["b"]=self.pi.host
        await self.poll()
        for h in self.hosts.values():
            saved=json.loads(h.room.branding.path.read_text())
            self.assertEqual(saved["materialPrices"],{b:90})
            self.assertIsNone(saved["rollPriceLedger"][a][2])
        async with self.mac.browser() as ui:
            saved = await ui.post(path, json=dict(id=b, rollPrice=60.5, netGrams=500,
                                                  revision=self.mac.room.prices.price(b)["revision"]))
            self.assertEqual(saved.status_code, 200)
        await self.poll()
        for h in self.hosts.values():
            entry = h.room.prices.price(b)
            self.assertEqual((entry["rollPrice"], entry["netGrams"], entry["amount"]), (60.5, 500, 121))
            self.assertEqual(len(h.room.prices.config["rollPriceLedger"][b]), 3)
            self.assertEqual(type(h.room.prices)(h.room.prices.config, None, None, None).price(b), entry)
        self.assertFalse(mesh.permitted("POST",path))
        async with self.mac.browser() as ui:
            self.assertEqual((await ui.get(self.pi.base+path)).status_code,404)
            self.assertEqual((await ui.get(path+"?spool="+b)).json()["amount"],121)
        self.assertEqual((await put(self.mac,"PLA",15)).status_code,422)
        self.assertEqual((await put(self.mac,a,-1)).status_code,422)

    async def test_brand_converges(self):
        import base64
        import branding
        path = "/manage/branding"
        old = branding.changed(branding.DEFAULT, dict(name="Ekily", pixels=base64.b64encode(bytes(65536)).decode()))
        old.pop("clock")
        self.pi.room.branding.config["branding"] = old
        await self.poll()
        for h in self.hosts.values():
            self.assertEqual(h.room.branding.config["branding"]["logo"], old["logo"])
        async def change(h, base, name):
            async with h.browser() as c:
                return await c.post(path, json=dict(revision=base["revision"], name=name, pixels=None))
        a = (await change(self.mac, old, "Mac edit")).json()
        b = (await change(self.desk, old, "Windows edit")).json()
        self.assertEqual(self.laptop.room.branding.config["branding"]["name"], "Ekily")
        await self.poll()
        best = max([a, b], key=branding.stamp)
        for h in self.hosts.values():
            self.assertEqual(json.loads(h.room.branding.path.read_text())["branding"], best)
        self.assertEqual((await change(self.pi, old, "stale")).status_code, 409)
        await change(self.laptop, best, "Labtender")
        await self.poll()
        self.assertEqual(self.mac.room.branding.config["branding"]["name"], "Labtender")
        self.pi.room.branding.config["branding"] = best | dict(clock=4, logo="bad")
        self.assertTrue(await self.mac.room.pull("b"))
        self.assertEqual(self.mac.room.branding.config["branding"]["name"], "Labtender")


class AgentRouting(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = StudioTests.asyncSetUp
    pair = StudioTests.pair
    poll = StudioTests.poll

    async def test_agent_owner_and_signed_paths(self):
        from agent_mcp.api import Dashboard, JobError
        from agent_mcp.service import Service
        from agent_mcp.uploads import Uploads
        from starlette.requests import Request
        from fastapi import FastAPI
        root = FastAPI()
        root.state.mcp_identity = self.mac.local
        @root.get("/api/v1/access")
        def access():
            return {"manage": True}

        @root.get(mesh.OVERVIEW)
        def listing():
            return {"devices": self.mac.room.devices(), "timestamp": 1}

        for h in [self.pi, self.desk]:
            def bind(host):
                @host.dashboard.get("/api/v1/devices/test")
                def device(request: Request):
                    assert request.scope.get("labtender.mcp")
                    return dict(id="test", name=host.host.name, printQueue=dict(items=[], revision=41))
            bind(h)

        req = Request(dict(type="http", client=("127.0.0.1", 54321), server=("127.0.0.1",8081),
                           headers=[(b"host", b"127.0.0.1:8081")]))
        api = Dashboard(root, self.mac.admin, req)
        service = Service(api, "queue", Uploads())
        for letter, h in [("b",self.pi),("c",self.desk)]:
            key = "@" + letter*32 + ":test"
            result = (await service.call("get_job_status", dict(device=key), None))["structuredContent"]
            self.assertEqual(result["id"], key)
            self.assertEqual(result["name"], h.host.name)
            self.assertEqual(result["printQueue"]["revision"], 41)
        async with self.mac.browser() as ui:
            self.assertEqual((await ui.get(self.desk.base+"/agent-v1/api/v1/devices/test")).status_code,403)
        with self.assertRaises(JobError):
            await service.call("move_queue_item", dict(device=key, revision=41, entry=99,
                               target_device="@"+32*"b"+":test",target_revision=2),None)
        with self.assertRaises(JobError):
            await service.call("remove_queue_item",dict(device=key,revision=41,entry=99),None)
        self.assertFalse(mesh.permitted("POST", "/agent-v1/manage/branding"))
        self.assertTrue(mesh.is_upload("/agent-v1/manage/jobs/upload"))
        for h in (self.pi, self.desk):
            for rev in (0,1):
                h.db.edit_queue("test", rev, add=dict(task="Test",record=1,plate=2))
        args = dict(device=key,revision=2,entries=[2,1])
        reordered = (await service.call("reorder_queue",args,None))["structuredContent"]
        self.assertEqual(reordered["device"],key)
        self.assertEqual([i["id"] for i in reordered["queue"]["items"]],[2,1])
        with self.assertRaises(JobError):
            await service.call("reorder_queue",args,None)
        await service.call("remove_queue_item",dict(device=key,revision=3,entry=2),None)
        self.assertEqual(self.desk.db.queue_details("test")["revision"],4)
        self.assertEqual(self.pi.db.queue_details("test")["revision"],2)
        from starlette.responses import Response
        from types import SimpleNamespace
        sha=self.desk.db.files({},())[0]["sha256"]
        node=self.desk.local["nodeId"]
        @self.desk.dashboard.get("/api/v1/files")
        def library():
            return dict(items=self.desk.db.files({},()))
        self.assertEqual((await service.call("list_files",dict(node=node),None))["structuredContent"]["items"][0]["sha256"],sha)
        status, raw, _ = await api.bound(node).exchange("GET",f"/manage/files/library/{sha}/2/download")
        self.assertEqual(status,200)
        self.assertEqual(hashlib.sha256(raw).hexdigest(),sha)
        self.assertEqual((await service.call("get_compute",dict(node=node),None))["structuredContent"]["coordinator"],node)
        opts=dict(node=node,sha256=sha,id="d"*32,provider="bambu-studio",model="A1",
                  plate=2,diameter="0.4",bed="textured",material="source")
        with patch.object(self.desk.room.plugins.scheduler,"launch",
                          return_value=SimpleNamespace(public=lambda:dict(phase="queued"))) as launch:
            await service.call("slice_file",opts,None)
            self.assertEqual(launch.call_args.args[2],raw)
            launch.assert_called_once()
        with self.assertRaises(JobError):
            await Service(api,"read",Uploads()).call("slice_file",opts,None)

    async def test_loopback_proof_requires_active_pairing(self):
        with patch.dict("os.environ", LABTENDER_DEMO="1"):
            import app
        from fastapi import HTTPException
        nonce="e"*32
        def check(host, **kw):
            with patch.object(app,"room",host.room),patch.object(app,"identity",host.local), \
                 patch.object(app,"demo",False),patch.object(app,"can_manage",return_value=True):
                return app.mcp_route(SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")),**kw)
        proof=check(self.mac,nonce=nonce,node="b"*32)
        self.assertEqual(check(self.pi,nonce=nonce,**proof)["verified"],"a"*32)
        with self.assertRaises(HTTPException):
            check(self.pi,nonce="f"*32,**proof)
        self.pi.room.links.pop("a")
        with self.assertRaises(HTTPException):
            check(self.pi,nonce=nonce,**proof)
