"""Synthetic links plus real TLS on loopback. No LAN packets or printer calls."""

import asyncio
import hashlib
import ipaddress
import os
import socket
import ssl
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from test_mesh import A, B, Host, choice

import lan_mesh
import mesh


class Loopback(lan_mesh.Direct):
    def local(self, remote):
        if remote == "127.0.0.1":
            return remote


class Routes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.a, self.b = [
            Host(Path(self.enterContext(tempfile.TemporaryDirectory())), host, node)
            for host, node in [(A, "a"), (B, "b")]
        ]
        self.left, self.right = self.a.room, self.b.room
        for host in self.a, self.b:
            self.addCleanup(host.db.db.close)

    def enable(self, tail=False):
        for host, other in [(self.a, self.b), (self.b, self.a)]:
            room = host.room
            room.direct = Loopback(room, {}, host.inbound)
            room.direct.nics = [(ipaddress.ip_network("127.0.0.0/8"), "127.0.0.1")]
            room.update(host.host if tail else None, {other.host.id: other.host} if tail else {})
            room.change({"action": "enable"})
            room.direct.alive = True
            _, room.direct.der = lan_mesh.credentials()
            room.direct.pin = hashlib.sha256(room.direct.der).hexdigest()

    async def pair(self):
        for host, other in [(self.a, self.b), (self.b, self.a)]:
            room = host.room
            with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(other)):
                await room.probe_direct(self.route(other.room))
            (item,) = room.status()["peers"]
            self.assertEqual(item["transport"], "lan")
            self.assertEqual(item["requesting"], host is self.b)
            room.change(choice(item))
            room.transport = self.client(other)
        for room in self.left, self.right:
            (pk,) = room.links
            self.assertTrue(await room.pull(pk))
            self.assertTrue(room.connected(pk))

    def client(self, other):
        return httpx.ASGITransport(app=other.room.direct.incoming, client=("127.0.0.1", 54123))

    def route(self, other):
        return lan_mesh.Route(
            "127.0.0.1",
            "127.0.0.1",
            other.identity["nodeId"],
            mesh.public(other.key),
            other.direct.pin,
            lan_mesh.pinned(other.direct.der),
        )

    async def test_remember_authenticated_overlay_across_restart(self):
        self.enable()
        await self.pair()
        pk, = self.left.links
        self.right.tail = B
        self.assertTrue(await self.left.pull(pk))
        recovered = mesh.Mesh(self.left.path, self.left.identity, self.left.persist)
        self.assertEqual(recovered.links[pk]["overlay"], B.ip)
        self.left.change(choice(self.left.status()["peers"][0], "remove"))
        self.assertNotIn(pk, self.left.links)

    async def test_forwarded_surge_requires_signed_paired_request(self):
        self.enable()
        await self.pair()
        mac, pi = self.left, self.right
        mac.surge_until = time.monotonic() + 90
        mac.surge_ip = "100.83.240.93"
        mac.direct.local = lambda _: None
        pk, = pi.links
        url = f"https://127.0.0.1:{lan_mesh.PORT}{mesh.PREFIX}{mesh.OVERVIEW}"
        headers = pi.sign(pk, "GET", mesh.OVERVIEW)
        headers["host"] = f"{mac.surge_ip}:{lan_mesh.PORT}"
        async with httpx.AsyncClient(transport=self.client(self.a)) as client:
            for bad in ({"host": "localhost"}, {"x-lab-tag": "0"*64}, {"x-lab-key": "1"*64}):
                self.assertEqual((await client.get(url, headers=headers | bad)).status_code, 403)
            self.assertEqual((await client.get(url, headers=headers)).status_code, 200)
            self.assertEqual((await client.get(url, headers=headers)).status_code, 403)
            mac.surge_until = 0
            self.assertEqual((await client.get(url, headers=headers | pi.sign(pk, "GET", mesh.OVERVIEW))).status_code, 403)
        pi.tail = B
        pi.tail_peers = {A.id: A}
        pi.reverse_hints[pk] = (pi.links[pk], time.monotonic()+90, A.ip)
        self.assertEqual(pi.overlay_target(pk), A.ip)
        pi.links.pop(pk)
        self.assertIsNone(pi.overlay_target(pk))

    async def test_surge_refreshes_even_when_stream_never_stalls(self):
        self.enable()
        await self.pair()
        mac = self.left
        pk, = mac.links
        peer = mac.visible[pk]
        mac.visible[pk] = replace(peer, direct=replace(peer.direct, source=None))
        mac.surge_until = time.monotonic() + 90
        stamps = []

        def reply(request):
            self.assertEqual(request.method, "GET")
            stamps.append(request.headers["x-lab-stamp"])
            return httpx.Response(200, headers={"content-type": mesh.FEED})

        async def continuous(*args):
            yield b"frame"
            clock.monotonic.return_value += 42
            yield b"frame"
            self.fail("Unbounded stream kept an expired reverse route")

        with (patch("mesh.time", wraps=time) as clock,
              patch("mesh.status_frames", continuous),
              patch.object(mac, "verified_reply", return_value=True),
              patch.object(mac, "accept_status", return_value=True)):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                for _ in range(2):
                    clock.monotonic.return_value = time.monotonic()
                    self.assertTrue(await mac.pull(pk, poll_client=client))
        self.assertEqual(len(set(stamps)), 2)

    async def test_surge_outbound_tls(self):
        from test_mesh import sliced
        self.enable()
        await self.pair()
        left, right = self.left, self.right
        pk, = left.links
        left.surge_until = time.monotonic() + 90
        left.transport = None
        left.clear_direct()
        right.clear_direct()
        self.assertFalse(right.visible)
        left.remember_overlay(pk, "192.168.1.10")
        self.assertNotIn("overlay", left.links[pk])
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with patch("lan_mesh.PORT", port), patch("mesh.NET", ipaddress.ip_network("127.0.0.0/8")):
            target = right.direct
            await target.open()
            self.addAsyncCleanup(target.close)
            right.tail = replace(B, ip="127.0.0.1")
            target.overlay = right.tail.ip
            target.local = lambda _: None
            hint = choice(left.status()["peers"][0], "overlay")
            with self.assertRaises(HTTPException):
                left.change(dict(hint, ip="10.1.2.3"))
            left.change(dict(hint, ip=target.overlay))
            self.assertFalse(left.connected(pk))
            # Leave the trusted LAN with no native tail or detectable proxy.
            # Exercise Direct.run itself, including a listener-free startup.
            await left.direct.close()
            left.surge_until = 0
            left.direct.nics = []
            left.update(None, {})
            self.assertTrue(left.available)
            self.assertEqual(left.here.ip, "")
            with patch("lan_mesh.interfaces", return_value=[]):
                task = asyncio.create_task(left.direct.run())
                try:
                    async with asyncio.timeout(3):
                        while not left.direct.alive:
                            await asyncio.sleep(.01)
                    self.assertFalse(left.direct.listeners)
                    self.assertFalse(left.direct.sockets)
                    await left.probe_overlay(pk)
                    self.assertTrue(await left.pull(pk))
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(left.direct.alive)
            left.direct.nics = right.direct.nics
            left.refresh_routes()
            left.direct.alive = True
            left.surge_until = time.monotonic() + 90
            real = right.key
            right.key = mesh.X25519PrivateKey.generate()
            await left.probe_overlay(pk)
            self.assertNotIn(pk, left.visible)
            right.key = real
            left.backoff.clear()
            await left.probe_overlay(pk)
            self.assertTrue(await left.pull(pk))
            self.assertEqual(left.status()["peers"][0]["transport"], "tailscale")
            self.assertFalse(right.visible)
            async with self.a.browser() as ui:
                base = self.b.base
                self.assertEqual((await ui.get(base + "/api/v1/devices/test/live")).content, b"test-camera")
                upload = await ui.post(base + mesh.UPLOAD + "?device=test", content=sliced(),
                    headers={"content-type":"application/octet-stream", "x-labtender-filename":"demo.3mf"})
                self.assertEqual(upload.status_code, 200, upload.text)
                job = dict(upload=upload.json()["upload"], plate=2, device="test", revision=0)
                queued = await ui.post(base + "/manage/reprint/queue", json=job)
                self.assertEqual(queued.status_code, 200, queued.text)
                self.assertEqual(queued.json()["revision"], 1)
            async def deliver(stamp):
                data = dict(timestamp=stamp,devices=[dict(left.snapshots[pk][0], state="RUNNING", progress=31)])
                return await left.accept_status(pk,left.visible[pk],left.here,left.links[pk],mesh.encode_status(data),None)
            now = time.time()
            self.assertFalse(await deliver(now-40))
            self.assertTrue(await deliver(now-5))
            last = left.reachable[pk]
            self.assertTrue(left.congested(pk))
            self.assertFalse(await deliver(now-6))
            self.assertEqual(last,left.reachable[pk])
            @self.b.dashboard.get("/api/v1/print-history")
            async def read_history():
                return {"items":[]}
            history = base+"/api/v1/print-history?device=test&limit=10"
            async with self.a.browser() as ui:
                self.assertEqual((await ui.get(history)).status_code,200)
            def dropped(request):
                raise httpx.ReadTimeout("temporary interruption")
            left.transport = httpx.MockTransport(dropped)
            self.assertFalse(await left.pull(pk))
            self.assertTrue(left.connected(pk))
            self.assertEqual(left.reachable[pk], last)
            left.reachable[pk] -= 31
            self.assertFalse(left.connected(pk))
            snapshot = left.devices()[0]
            self.assertTrue(snapshot["meshQuality"]["reconnecting"])
            self.assertFalse(snapshot["online"])
            self.assertEqual(snapshot["lastState"], "RUNNING")
            self.assertIsNone(snapshot["printQueue"])
            async with self.a.browser() as ui:
                cached = await ui.get(history)
                self.assertIn("x-lab-snapshot",cached.headers)
                self.assertEqual(cached.json()["items"],[])
                self.assertEqual((await ui.post(base+"/manage/reprint/queue",json=job)).status_code,503)
            left.quality[pk]["seen"] -= 31
            self.assertTrue(await deliver(now))
            self.assertEqual(left.quality[pk]["gaps"],1)
            left.transport = None
            self.assertTrue(await left.pull(pk))
            left.surge_until = 0
            left.refresh_routes()
            self.assertTrue(left.connected(pk))
            left.clear_direct()
            self.assertFalse(left.tailscale_proxy)
            await left.probe_overlay(pk)
            self.assertTrue(await left.pull(pk))
            await left.probe_direct(self.route(right))
            self.assertEqual(left.status()["peers"][0]["transport"], "lan")
            left.clear_direct()
            await left.probe_overlay(pk)
            self.assertTrue(await left.pull(pk))
            right.change(choice(right.status()["peers"][0], "remove"))
            self.assertFalse(await left.pull(pk))
            self.assertFalse(left.connected(pk))
            self.assertEqual(right.links, {})
            self.assertEqual(right.identity, self.b.local)

    async def test_paired_lan_rediscovery_preserves_snapshots_until_real_removal(self):
        self.enable()
        left, right = self.left, self.right
        for room in (left, right):
            await room.views.start()
            self.addAsyncCleanup(room.views.close)
        await self.pair()
        pk, = left.links
        sender, = right.links
        scope = left.views.scope()
        left.reachable.clear()
        left.views.disconnect(pk)
        # After a restart the listener can be ready before the first
        # reciprocal LAN beacon. No dashboard request may be dispatched.
        right.clear_direct()
        self.assertNotIn(sender, right.visible)
        self.assertIn(sender, right.links)
        replies = []

        async def seen(response):
            replies.append(response.status_code)

        async with left.client(left.visible[pk], 3) as client:
            client.event_hooks["response"].append(seen)
            self.assertFalse(await left.pull(pk, poll_client=client))
        self.assertEqual(replies, [503])
        self.assertFalse(left.connected(pk))
        self.assertEqual(scope, left.views.scope())
        row, = left.devices(dashboard=True)
        self.assertFalse(row["online"])
        self.assertIsNone(row["printQueue"])
        self.assertFalse(row["canReprint"])
        with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.a)):
            await right.probe_direct(self.route(left))
        self.assertTrue(await left.pull(pk))
        self.assertEqual(scope, left.views.scope())
        right.change(choice(right.status()["peers"][0], "remove"))
        self.assertFalse(await left.pull(pk))
        self.assertNotEqual(scope, left.views.scope())
        self.assertFalse(left.devices(dashboard=True))
        self.assertFalse(left.snapshot_nodes())

    async def test_stalled_network_observer_keeps_offline_views_across_restart(self):
        self.enable()
        left, right = self.left, self.right
        await left.views.start()
        self.addAsyncCleanup(left.views.close)
        await self.pair()
        pk, = left.links
        sender, = right.links
        scope = left.views.scope()
        replies = []

        async def observed(response):
            replies.append(response.status_code)

        async with left.client(left.visible[pk], 3) as client:
            client.event_hooks["response"].append(observed)
            for _ in range(3):
                # TLS is up and both machines can see each other. The local
                # network observer on the slow receiver has missed its deadline.
                right.last -= mesh.MAX_AGE + 1
                self.assertTrue(right.direct.alive)
                self.assertIn(sender, right.visible)
                self.assertFalse(right.available)
                for _ in range(2):
                    self.assertFalse(await left.pull(pk, poll_client=client))
                    self.assertEqual(replies[-1], 503)
                    self.assertEqual(scope, left.views.scope())
                    self.assertFalse(left.connected(pk))
                    self.assertEqual(len(left.snapshot_nodes()), 1)
                    row, = left.devices(dashboard=True)
                    self.assertFalse(row["online"] or row["meshOnline"] or row["canReprint"])
                    self.assertIsNone(row["printQueue"])
                right.update(None, {})
                self.assertTrue(await left.pull(pk))
                self.assertTrue(left.connected(pk))
            right.last -= mesh.MAX_AGE + 1
            self.assertFalse(await left.pull(pk, poll_client=client))
        await left.views.close()
        fresh = mesh.Mesh(left.path, left.identity.copy(), left.persist)
        await fresh.views.start()
        self.addAsyncCleanup(fresh.views.close)
        row, = fresh.devices(dashboard=True)
        self.assertEqual(fresh.views.scope(), scope)
        self.assertFalse(row["online"] or row["meshOnline"] or row["canReprint"])
        self.assertIsNone(row["printQueue"])
        self.assertEqual(fresh.devices(), [])

    async def test_stale_local_discovery_is_not_a_new_account(self):
        self.enable()
        left = self.left
        await left.views.start()
        self.addAsyncCleanup(left.views.close)
        await self.pair()
        scope = left.views.scope()
        left.last -= mesh.MAX_AGE + 1
        self.assertFalse(left.available)
        result = left.topology()
        self.assertFalse(result["ready"])
        self.assertFalse(result["mismatch"])
        peer, = result["peers"]
        self.assertFalse(peer["connected"])
        device, = peer["devices"]
        self.assertFalse(device["online"])
        self.assertEqual(scope, left.views.scope())
        left.here = replace(left.here, owner="different")
        result = left.topology()
        self.assertTrue(result["mismatch"])
        self.assertNotIn("devices", result["peers"][0])
        self.assertFalse(left.devices(dashboard=True))
        self.assertNotEqual(scope, left.views.scope())

    async def test_stalled_network_observer_does_not_serve_or_mask_a_denial(self):
        self.enable()
        await self.pair()
        left, right = self.left, self.right
        pk, = left.links
        remove = choice(right.status()["peers"][0], "remove")
        right.last -= mesh.MAX_AGE + 1
        url = f"https://127.0.0.1:{lan_mesh.PORT}{mesh.PREFIX}"
        query = mesh.studio.QUERY
        endpoint = url + mesh.OVERVIEW + "?" + query
        async with httpx.AsyncClient(transport=self.client(self.b)) as client:
            signed = left.sign(pk, "GET", mesh.OVERVIEW, query)
            for change in ({"x-lab-tag": "0"*64}, {"origin": "http://example.test"},
                           {"x-lab-to": "other"}, {"x-lab-key": "f"*64}):
                self.assertEqual((await client.get(endpoint, headers=signed | change)).status_code, 403)
            live = "/api/v1/devices/test/live"
            self.assertEqual((await client.get(url + live, headers=left.sign(pk, "GET", live))).status_code, 403)
            reply = await client.get(endpoint, headers=signed)
            self.assertEqual((reply.status_code, reply.content), (503, b""))
            self.assertNotIn("x-lab-reply", reply.headers)
            self.assertEqual((await client.get(endpoint, headers=signed)).status_code, 403)
            right.update(None, {})
            right.change(remove)
            right.last -= mesh.MAX_AGE + 1
            signed = left.sign(pk, "GET", mesh.OVERVIEW, query)
            self.assertEqual((await client.get(endpoint, headers=signed)).status_code, 403)
            self.assertFalse(await left.pull(pk))
            self.assertFalse(left.can_snapshot(pk))

    async def test_discovery_change_while_draining_an_authenticated_poll(self):
        self.enable()
        left, right = self.left, self.right
        await left.views.start()
        self.addAsyncCleanup(left.views.close)
        await self.pair()
        pk, = left.links
        scope = left.views.scope()
        remove = choice(right.status()["peers"][0], "remove")

        async def interrupted(scope, receive, send):
            async def read():
                event = await receive()
                if event.get("type") == "http.request" and not event.get("more_body"):
                    change()
                return event
            await right.direct.incoming(scope, read, send)

        left.transport = httpx.ASGITransport(app=interrupted, client=("127.0.0.1", 54123))
        change = right.clear_direct
        self.assertFalse(await left.pull(pk))
        self.assertEqual(left.views.scope(), scope)
        self.assertFalse(left.connected(pk))
        self.assertEqual(len(left.devices(dashboard=True)), 1)
        with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.a)):
            await right.probe_direct(self.route(left))
        change = lambda: right.change(remove)
        self.assertFalse(await left.pull(pk))
        self.assertNotEqual(left.views.scope(), scope)
        self.assertEqual(left.devices(dashboard=True), [])

    async def test_lan_rediscovery_only_defers_fresh_authenticated_overview(self):
        self.enable()
        await self.pair()
        left, right = self.left, self.right
        pk, = left.links
        right.clear_direct()
        url = f"https://127.0.0.1:{lan_mesh.PORT}{mesh.PREFIX}"
        query = mesh.studio.QUERY
        endpoint = url + mesh.OVERVIEW + "?" + query
        async with httpx.AsyncClient(transport=self.client(self.b)) as client:
            signed = left.sign(pk, "GET", mesh.OVERVIEW, query)
            for change in ({"x-lab-to": "other"}, {"x-lab-key": "f"*64},
                           {"x-lab-tag": "0"*64}, {"origin": "http://example.test"}):
                self.assertEqual((await client.get(endpoint, headers=signed | change)).status_code, 403)
            blocked = "/api/v1/devices/test/live"
            reply = await client.get(url + blocked, headers=left.sign(pk, "GET", blocked))
            self.assertEqual(reply.status_code, 403)
            reply = await client.get(endpoint, headers=signed)
            self.assertEqual((reply.status_code, reply.content), (503, b""))
            self.assertEqual((await client.get(endpoint, headers=signed)).status_code, 403)
            self.assertFalse(right.visible)
            self.assertFalse(right.reachable)

    async def test_without_tailscale_pair_read_and_revoke(self):
        self.enable()
        await self.pair()
        state = self.left.topology()
        self.assertTrue(state["ready"])
        self.assertFalse(state["tailscale"])
        self.assertTrue(state["peers"][0]["connected"])
        async with self.a.browser() as client:
            result = await client.get(self.b.base + "/api/v1/devices/test/live")
            self.assertEqual(result.content, b"test-camera")
        self.left.change(choice(self.left.status()["peers"][0], "remove"))
        self.assertFalse(await self.right.pull(next(iter(self.right.links))))

    async def test_pause_keeps_identity_but_blocks_native_tail_and_lan(self):
        self.enable(tail=True)
        self.a.connect(self.b)
        self.b.connect(self.a)
        for room, peer in [(self.left, B), (self.right, A)]:
            await room.probe(peer)
            room.change(choice(room.status()["peers"][0]))
        room = self.left
        self.assertTrue(await room.pull(B.id))
        identity = room.status()["key"]
        self.assertTrue(room.change(dict(action="pause"))["paused"])
        self.a.connect(self.b)
        recovered = mesh.Mesh(room.path, room.identity, room.persist)
        recovered.update(A, {B.id: B})
        self.assertTrue(recovered.paused)
        self.assertFalse(recovered.visible)
        self.assertIn(B.id, recovered.links)
        self.assertFalse(room.trusted(B.id))
        self.assertFalse(room.tls_enabled)
        self.assertFalse(room.visible)
        self.assertFalse(await self.right.pull(A.id))
        self.assertIn(B.id, room.links)
        room.change(dict(action="overlayOnly"))
        self.assertTrue(room.overlay_only)
        self.assertFalse(room.lan_enabled)
        room.change(dict(action="pause"))
        room.change(dict(action="lan", enabled=True))
        self.assertEqual(room.status()["key"], identity)
        self.assertTrue(room.lan_enabled)
        self.assertTrue(await room.pull(B.id))

    async def test_paired_tail_prefers_direct_then_falls_back(self):
        self.enable(tail=True)
        self.a.connect(self.b)
        self.b.connect(self.a)
        for room, peer in [(self.left, B), (self.right, A)]:
            await room.probe(peer)
            room.change(choice(room.status()["peers"][0]))
        self.assertTrue(await self.left.pull(B.id))
        for host, other in [(self.a, self.b), (self.b, self.a)]:
            with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(other)):
                await host.room.probe_direct(self.route(other.room))
            host.room.transport = self.client(other)
        self.assertTrue(await self.left.pull(B.id))
        self.assertEqual(self.left.topology()["peers"][0]["transport"], "lan")
        self.left.update(None, {})
        self.assertTrue(await self.left.pull(B.id))
        self.a.connect(self.b)
        self.left.routes[B.id] = (self.left.visible[B.id], time.monotonic() - 1)
        self.left.refresh_routes()
        self.assertTrue(await self.left.pull(B.id))
        self.assertEqual(self.left.topology()["peers"][0]["transport"], "tailscale")
        self.assertEqual(len(self.left.devices()), 1)
        self.left.update(A, {B.id: replace(B, owner="new-owner")})
        self.assertFalse(self.left.trusted(B.id))

    async def test_lan_pair_can_later_join_tail(self):
        self.enable()
        await self.pair()
        self.a.connect(self.b)
        self.b.connect(self.a)
        for room in self.left, self.right:
            room.change({"action": "lan", "enabled": False})
        await self.left.probe(B)
        await self.right.probe(A)
        for room in self.left, self.right:
            self.assertTrue(await room.pull(next(iter(room.links))))
            (peer,) = room.status()["peers"]
            self.assertEqual(peer["transport"], "tailscale")

    async def test_untrusted_beacons_cannot_steer_requests(self):
        self.enable()
        await self.pair()
        (pk,) = self.left.links
        old = self.left.visible[pk]
        with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.b)):
            await self.left.probe_direct(replace(self.route(self.right), pin="b" * 64))
            await self.left.probe_direct(replace(self.route(self.right), key="c" * 64))
        self.assertEqual(self.left.visible[pk], old)
        self.left.change({"action": "lan", "enabled": False})
        self.assertFalse(self.left.connected(pk))
        with self.assertRaises(HTTPException):
            await self.left.file_request(pk, mesh.OVERVIEW, 512)
        self.assertFalse(self.left.routes)

    async def test_real_tls_pins_certificate_and_never_serves_admin_or_ambient_http(self):
        self.enable()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with patch("lan_mesh.PORT", port):
            target = self.right.direct
            await target.open()
            try:
                route = self.route(self.right)
                await self.left.probe_direct(route)
                self.assertEqual(len(self.left.found), 1)
                self.assertEqual(self.left.status()["peers"][0]["transport"], "lan")
                async with httpx.AsyncClient(verify=route.context, trust_env=False) as client:
                    for path in ("/manage/devices", "/healthz", "/mesh/v1/api/v1/overview"):
                        result = await client.get(f"https://127.0.0.1:{port}" + path)
                        self.assertEqual(result.status_code, 403)
                async with httpx.AsyncClient(
                    verify=lan_mesh.pinned(self.left.direct.der), trust_env=False
                ) as client:
                    # Only the client must reject the wrong certificate.
                    # Python may also log a peer reset on the server.
                    loop = asyncio.get_running_loop()
                    previous = loop.get_exception_handler()

                    def ignore_tls_reset(loop, context):
                        if context.get(
                            "message"
                        ) == "Error on transport creation for incoming connection" and isinstance(
                            context.get("exception"), ConnectionResetError
                        ):
                            return
                        if previous:
                            previous(loop, context)
                        else:
                            loop.default_exception_handler(context)

                    loop.set_exception_handler(ignore_tls_reset)
                    self.addCleanup(loop.set_exception_handler, previous)
                    with self.assertRaises(httpx.ConnectError):
                        await client.get(route.url("/hello"))
            finally:
                await target.close()

    async def test_campus_mode_keeps_only_overlay_tls_and_no_udp_discovery(self):
        from test_membership import create, enroll
        import studio_members

        self.enable()
        a, b = self.left, self.right
        a.surge_until = time.monotonic() + 60
        campus = b.direct
        campus.nics = [(ipaddress.ip_network("192.0.2.0/24"), "192.0.2.7")]
        campus.overlay = "127.0.0.1"
        b.update(replace(B, ip=campus.overlay), {})
        create(a)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        network = ipaddress.ip_network("127.0.0.0/8")
        with (patch("lan_mesh.PORT", port), patch("mesh.NET", network),
              patch.object(studio_members, "OVERLAY", network)):
            enroll(a, b)
            b.change({"action": "overlayOnly"})
            self.assertFalse(b.lan_enabled)
            self.assertTrue(b.tls_enabled)
            self.assertFalse(campus.alive)
            await campus.open()
            try:
                self.assertEqual(len(campus.listeners), 1)
                self.assertEqual(campus.listeners[0].sockets[0].getsockname(), ("127.0.0.1", port))
                self.assertEqual(campus.sockets, [])
                campus.receive(a.direct.beacon(), "127.0.0.1")
                self.assertFalse(campus.probing)
                async with httpx.AsyncClient(transport=self.client(self.b)) as client:
                    response = await client.get(f"https://192.0.2.7:{port}/mesh/v1/hello")
                    self.assertEqual(response.status_code, 403)
                pk, = a.links
                await a.probe_overlay(pk)
                self.assertTrue(await a.pull(pk))
                self.assertEqual(a.topology()["peers"][0]["transport"], "tailscale")
                clone = mesh.Mesh(b.path, b.identity, b.persist)
                clone.direct = Loopback(clone, {}, self.b.inbound)
                clone.direct.nics = campus.nics
                clone.update(None, {})
                self.assertTrue(clone.overlay_only)
                self.assertFalse(clone.lan_enabled)
                self.assertFalse(clone.visible)
                b.change({"action": "lan", "enabled": True})
                self.assertFalse(campus.alive)
                self.assertFalse(campus.listeners)
                self.assertTrue(b.lan_enabled)
                self.assertFalse(b.overlay_only)
            finally:
                await campus.close()

    async def test_private_enrollment_never_opens_the_lan(self):
        self.enable(tail=True)
        a = self.left
        a.change({"action": "disable"})
        a.change({"action": "enableOverlay"})
        self.assertFalse(a.lan_enabled)
        self.assertTrue(a.overlay_only)
        self.assertFalse(a.direct.alive)
        self.assertTrue(a.status()["workspace"]["code"])
        with patch("mesh.httpx.AsyncHTTPTransport") as outbound:
            await a.probe_direct(self.route(self.right))
            outbound.assert_not_called()
        a.change({"action": "disable"})
        a.update(None, {})
        with self.assertRaises(HTTPException):
            a.change({"action": "enableOverlay"})
        self.assertFalse(a.key)

    async def test_workspace_join_over_loopback_tls_then_remove(self):
        from test_membership import create, edit, remove

        self.enable()
        a, b = self.left, self.right
        create(b)
        a.status()
        b.status()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with patch("lan_mesh.PORT", port):
            await b.direct.open()
            try:
                # Simulate discovery at the other end, then deliver and
                # consume the invitation over an actual pinned TLS socket.
                with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.a)):
                    await b.probe_direct(self.route(a))
                card, = b.status()["workspace"]["candidates"]
                self.assertFalse(a.links or b.links)
                edit(b, "invite", code=card["code"], fingerprint=card["fingerprint"])
                await a.probe_direct(self.route(b))
                offer, = a.status()["workspace"]["invitations"]
                self.assertFalse(a.links)
                edit(a, "join", id=offer["id"], group=offer["group"], version=offer["version"])
                with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.a)):
                    await b.probe_direct(self.route(a))
                pk, = a.links
                self.assertTrue(await a.pull(pk))
                self.assertEqual(a.topology()["peers"][0]["transport"], "lan")
                self.assertTrue(a.topology()["peers"][0]["automatic"])
                remove(b, a)
                self.assertFalse(await a.pull(pk))
                self.assertTrue(a.workspace.status()["revoked"])
                self.assertFalse(a.links or b.links)
            finally:
                await b.direct.close()

    async def test_beacon_needs_live_pairing_window_or_existing_link(self):
        self.enable()
        target = self.left.direct
        with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.b)):
            self.left.search_until = 0
            target.receive(self.right.direct.beacon(), "127.0.0.1")
            self.assertFalse(target.probing)
            self.left.status()
            target.last_seen.clear()
            target.receive(self.right.direct.beacon(), "127.0.0.1")
            await asyncio.gather(*target.probing.values())
            (item,) = self.left.status()["peers"]
            self.assertFalse(item["approved"])
            self.left.change(choice(item))
            self.left.search_until = 0
            target.last_seen.clear()
            target.receive(self.right.direct.beacon(), "127.0.0.1")
            await asyncio.gather(*target.probing.values())
            self.assertFalse(self.left.connected(item["id"]))
            self.assertTrue(self.left.status()["peers"][0]["approved"])

    async def test_camera_read_switches_from_lan_to_verified_native_tailnet(self):
        self.enable(tail=True)
        self.a.connect(self.b)
        self.b.connect(self.a)
        await self.pair()
        calls = []
        tail = httpx.ASGITransport(app=self.b.inbound, client=(A.ip, 54321))

        async def broken_lan(req):
            calls.append((req.method, req.url.scheme, req.url.path.split("/")[-1]))
            if req.url.scheme == "https":
                raise httpx.ReadTimeout("lost LAN")
            return await tail.handle_async_request(req)

        self.left.transport = httpx.MockTransport(broken_lan)
        async with self.a.browser() as browser:
            response = await browser.get(self.b.base + "/api/v1/devices/test/live")
        self.assertEqual(response.content, b"test-camera")
        self.assertEqual(calls, [("GET", "https", "live"), ("GET", "http", "overview"),
                                 ("GET", "http", "live")])
        self.assertEqual(self.left.status()["peers"][0]["transport"], "tailscale")
        self.b.printer.client.publish.assert_not_called()

    async def test_only_read_poll_can_fall_back_on_network_failure(self):
        self.enable(tail=True)
        self.a.connect(self.b)
        self.b.connect(self.a)
        await self.pair()
        calls = []
        tail = httpx.ASGITransport(app=self.b.inbound, client=(A.ip, 54321))

        async def invalid_peer(request):
            calls.append((request.method, request.url.scheme))
            raise httpx.ConnectError("TLS verification failed") from ssl.SSLCertVerificationError()

        self.left.transport = httpx.MockTransport(invalid_peer)
        self.assertFalse(await self.left.pull(B.id))
        self.assertEqual(calls, [("GET", "https")])
        self.assertIsNotNone(self.left.visible[B.id].direct)
        calls.clear()

        async def link(request):
            calls.append((request.method, request.url.scheme))
            if request.url.scheme == "https":
                raise httpx.ConnectError("disconnected")
            return await tail.handle_async_request(request)

        self.left.transport = httpx.MockTransport(link)
        self.assertTrue(await self.left.pull(B.id))
        self.assertEqual(calls, [("GET", "https"), ("GET", "http")])
        self.assertEqual(self.left.status()["peers"][0]["transport"], "tailscale")
        self.left.backoff.clear()
        with patch("mesh.httpx.AsyncHTTPTransport", return_value=self.client(self.b)):
            await self.left.probe_direct(self.route(self.right))
        self.left.transport = self.client(self.b)
        self.assertTrue(await self.left.pull(B.id))
        lan = self.client(self.b)

        async def accept_preflight(request):
            if request.method == "GET":
                return await lan.handle_async_request(request)
            return await link(request)

        self.left.transport = httpx.MockTransport(accept_preflight)
        calls.clear()
        with self.assertRaises(HTTPException):
            await self.left.file_request(B.id, mesh.UPLOAD, 512, body=b"sample")
        self.assertEqual(calls, [("POST", "https")])

    @unittest.skipUnless(os.environ.get("LABTENDER_TEST_BAMBU_CLI") == "1", "requires Bambu Studio")
    async def test_real_tls_3d_model_to_verified_slice_without_tail(self):
        from test_host_plugins import ENABLE, HEAD, ID, JOB, STL, cube

        import new_jobs
        import reprint

        self.enable()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with patch("lan_mesh.PORT", port):
            await self.right.direct.open()
            try:
                await self.pair()
                self.left.transport = None
                async with self.b.browser() as admin:
                    result = await admin.post("/manage/plugins", json=ENABLE)
                    self.assertTrue(result.json()[0]["available"])
                self.assertTrue(await self.left.pull(next(iter(self.left.links))))
                async with self.a.browser() as client:
                    (worker,) = (await client.get("/manage/slicing")).json()
                    self.assertEqual(worker["transport"], "lan")
                    route = self.b.base + JOB
                    model = cube()
                    post = await client.post(route + STL, headers=HEAD, content=model)
                    self.assertEqual(post.status_code, 200, post.text)
                    self.assertEqual(post.json()["inputSha256"], hashlib.sha256(model).hexdigest())
                    await self.right.plugins.items[ID].task
                    status = (await client.get(route)).json()
                    self.assertEqual(status["phase"], "ready", status)
                    data = (await client.get(route + "/download")).content
                    self.assertEqual(hashlib.sha256(data).hexdigest(), status["result"]["sha256"])
                    doc, target = new_jobs.inspect_file(self.a.printer, data, "demo.gcode.3mf")
                    _, plan = reprint.load_slice(None, None, "test", document=doc, plate=1)
                    self.assertEqual(target, "Bambu Lab A1")
                    self.assertEqual(plan["filaments"][0]["color"], "0078FF")
                    self.assertEqual((await client.post(route + "/cancel", json={})).status_code, 200)
                    self.assertEqual((await client.get(route)).status_code, 404)
                    self.assertEqual((await client.get(self.b.base + "/manage/plugins")).status_code, 404)
                    self.a.printer.client.publish.assert_not_called()
                    self.b.printer.client.publish.assert_not_called()
            finally:
                await self.right.direct.close()

    def test_on_link_only(self):
        direct = lan_mesh.Direct(self.left, {}, None)
        direct.nics = [(ipaddress.ip_network("192.168.5.0/24"), "192.168.5.18")]
        self.assertEqual(direct.local("192.168.5.11"), "192.168.5.18")
        for ip in ["192.168.5.18", "192.168.5.255", "192.168.5.0", "10.0.0.1", "100.90.5.6", "::1"]:
            self.assertIsNone(direct.local(ip))

    def test_interface_choices_match_local_enrollment(self):
        a = "Ethernet", ipaddress.ip_network("192.168.20.0/24"), "192.168.20.9"
        b = "Wi-Fi", ipaddress.ip_network("10.0.8.0/24"), "10.0.8.31"
        with patch("windows_host.networks", return_value=[a, b]):
            self.assertEqual(lan_mesh.interfaces(dict(local_only=True, devices=[])), [a[1:], b[1:]])
            for windows in [False, True]:
                config = dict(local_only=windows, interface=a[0], lan=str(a[1]), devices=[{}])
                self.assertEqual(lan_mesh.interfaces(config), [a[1:]])
        with patch("windows_host.networks", return_value=[a, ("Bridge", a[1], "192.168.20.5")]):
            self.assertEqual(lan_mesh.interfaces(dict(local_only=True)), [])

    def test_printer_sessions_have_distinct_ids_even_with_identical_config(self):
        import ssl

        import printers

        device = dict(
            id="a1", name="Printer", model="A1", host="192.0.2.5", serial="TESTA112345", code="example1"
        )
        with patch(
            "printers.ssl.create_default_context",
            side_effect=lambda **kw: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        ):
            clients = [printers.Printer(device, "test-ca").client for _ in range(2)]
        self.assertNotEqual(clients[0]._client_id, clients[1]._client_id)
        for client in clients:
            self.assertRegex(client._client_id, rb"^lt[a-f0-9]{20}$")
            self.assertFalse(client.is_connected())
