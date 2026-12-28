"""Three signed voters with real TLS, Toxiproxy and a reboot from disk.

Translate the fixture's virtual addresses only at socket boundaries. Neither
the bootstrap nor the authenticated HTTP client can reach any non-loopback
address. No NIC discovery, broadcast, production data or device operations.
"""
import argparse
import asyncio
from collections import Counter
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpcore
import httpx

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, default=Path.cwd())
parser.add_argument("--toxiproxy", type=Path, required=True)
parser.add_argument("--dial", type=float, default=1.5, help="Additional time before each test dial")
parser.add_argument("--latency", type=int, default=85, help="Milliseconds per direction in Toxiproxy")
parser.add_argument("--jitter", type=int, default=20)
parser.add_argument("--rate", type=int, default=48, help="Downstream KB/s")
parser.add_argument("--rounds", type=int, default=1)
parser.add_argument("--seed", type=int, default=241227)
parser.add_argument("--check", action="store_true")
parser.add_argument("--cold-only", action="store_true")
parser.add_argument("--status-stream", action="store_true", help="Use a continuous authenticated delta feed")
parser.add_argument("--stall-read", action="store_true", help="Hold a voter response past the foreground deadline")
parser.add_argument("--watch-switch", action="store_true", help="Include the real app network polling interval")
args = parser.parse_args()
# Always use the same fixtures across different source trees and signed bundles.
sys.path[:0] = [str(args.source.resolve()), str(Path(__file__).resolve().parent)]
import lan_mesh
import mesh
from studio_consensus import Unavailable
import test_membership
from test_studio_center import Lab

LOCAL = "127.0.0.1"


def port():
    with socket.socket() as sock:
        sock.bind((LOCAL, 0))
        return sock.getsockname()[1]


async def idle():
    await asyncio.Future()


class Drill(Lab):
    voters = "bc"
    directly_reachable = "bc"
    setup_budget = 5

    async def proxies(self):
        api = port()
        proc = subprocess.Popen([args.toxiproxy, "-host", LOCAL, "-port", str(api), "-seed", str(args.seed)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

        def shutdown():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        self.addCleanup(shutdown)
        self.admin = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://%s:%d" % (LOCAL, api), trust_env=False))
        for _ in range(100):
            self.assertIsNone(proc.poll())
            try:
                (await self.admin.get("/version")).raise_for_status()
                break
            except httpx.ConnectError:
                await asyncio.sleep(.05)
        else:
            self.fail("no local Toxiproxy")
        self.ports = {}
        for name in ("b", "c", "stuck"):
            dest = self.servers["b" if name == "stuck" else name]
            self.ports[name] = port()
            (await self.admin.post("/proxies", json=dict(
                name=name, listen=f"{LOCAL}:{self.ports[name]}", upstream=f"{LOCAL}:{dest}"))).raise_for_status()
            if name == "stuck":
                await self.toxic(name, "timeout", "downstream", timeout=0)
                continue
            for stream in ("upstream", "downstream"):
                if args.latency:
                    await self.toxic(name, "latency", stream, latency=args.latency, jitter=args.jitter)
            if args.rate:
                await self.toxic(name, "bandwidth", "downstream", rate=args.rate)

    async def toxic(self, name, kind, stream, **values):
        response = await self.admin.post(f"/proxies/{name}/toxics", json=dict(
            type=kind, name=kind + stream, stream=stream, attributes=values))
        response.raise_for_status()

    async def enable(self, name, state):
        (await self.admin.post("/proxies/" + name, json=dict(enabled=state))).raise_for_status()

    def routes(self):
        self.blocked = asyncio.Event()
        self.use_old_link = False
        self.counts = Counter()
        self.started = time.monotonic()
        original = httpcore.AnyIOBackend.connect_tcp
        fetch = asyncio.open_connection
        destinations = {self.hosts[k].host.ip: k for k in self.voters}

        async def translate(host, remote, kind):
            host = host.decode() if isinstance(host, bytes) else host
            if host == LOCAL:
                self.assertIn(remote, (self.admin.base_url.port,))
                return remote
            self.assertIn(host, destinations)
            self.assertEqual(remote, lan_mesh.PORT)
            key = destinations[host]
            if key not in self.directly_reachable:
                self.counts[key + "-blocked"] += 1
                raise OSError("Isolated voter offline")
            if key == "b" and self.use_old_link:
                key = "stuck"
                self.blocked.set()
            self.counts[key + "-" + kind] += 1
            if key != "stuck":
                await asyncio.sleep(args.dial)
            return self.ports[key]

        async def dial(backend, host, port, *a, **kw):
            return await original(backend, LOCAL, await translate(host, port, "tls"), *a, **kw)

        async def bootstrap(host, port, **kw):
            return await fetch(LOCAL, await translate(host, port, "leaf"), **kw)

        self.enterContext(patch.object(httpcore.AnyIOBackend, "connect_tcp", dial))
        self.enterContext(patch.object(asyncio, "open_connection", bootstrap))

    async def serve(self, key):
        host = self.hosts[key]
        host.status_stream = args.status_stream
        room = host.room
        room.update(host.host, {})
        service = room.direct = lan_mesh.Direct(room, {}, host.inbound)
        if not room.overlay_only:
            room.change(dict(action="overlayOnly"))
        service.overlay = host.host.ip
        socket_incoming = service.incoming

        async def incoming(scope, receive, send):
            self.assertEqual(scope["server"][0], LOCAL)
            self.assertEqual(scope["client"][0], LOCAL)
            real = dict(scope, server=(host.host.ip, lan_mesh.PORT),
                        client=(self.a.here.ip, scope["client"][1]))
            task = asyncio.current_task()
            self.incoming.add(task)
            try:
                await socket_incoming(real, receive, send)
            finally:
                self.incoming.discard(task)

        service.incoming = incoming
        loop = asyncio.get_running_loop()
        listen = loop.create_server

        async def bind(factory, address, remote, **kw):
            self.assertEqual((address, remote), (host.host.ip, lan_mesh.PORT))
            return await listen(factory, LOCAL, self.servers[key], **kw)

        with patch.object(loop, "create_server", bind):
            await service.open()
        self.addAsyncCleanup(service.close)

    async def start_client(self):
        self.counts.clear()
        self.started = time.monotonic()
        self.a = test_membership.reboot(self, "a")
        room = self.a
        room.transport = None
        room.update(self.hosts["a"].host, {})
        for k in self.directly_reachable:
            room.remember_overlay(k, self.hosts[k].host.ip)
            self.hosts[k].room.update(self.hosts[k].host, {})
        direct = room.direct = lan_mesh.Direct(room, {}, self.hosts["a"].inbound)
        if not room.overlay_only:
            room.change(dict(action="overlayOnly"))
        direct.alive = True
        _, direct.der = lan_mesh.credentials()
        direct.pin = hashlib.sha256(direct.der).hexdigest()
        # No discovery or real NICs. Keep the production route-expiry tick.
        async def expire():
            while True:
                room.refresh_routes()
                await asyncio.sleep(lan_mesh.INTERVAL)

        direct.run = expire
        room.chat.bridge.run = idle
        self.assertTrue(room.center.clean())
        self.assertEqual(room.center.state.voters, self.seats)
        self.assertFalse(room.center.can_edit())
        self.assertFalse(room.connected("b"))
        self.assertEqual(room.center.journal.position(), self.position)
        self.client = room.center
        self.workers = [asyncio.create_task(room.run()), asyncio.create_task(self.client.run())]

    async def stop_client(self):
        if self.workers:
            for worker in self.workers:
                worker.cancel()
            results = await asyncio.gather(*self.workers, return_exceptions=True)
            self.workers = []
            for result in results:
                self.assertIsInstance(result, asyncio.CancelledError)

    async def refresh(self):
        while True:
            for k in "abc":
                self.hosts[k].room.last = time.monotonic()
            await asyncio.sleep(.3)

    def time(self):
        return round(time.monotonic() - self.started, 3)

    async def until(self, condition, seconds):
        async with asyncio.timeout(seconds):
            while not condition():
                for task in self.workers:
                    if task.done():
                        await task
                        self.fail("worker exited")
                await asyncio.sleep(.02)
        return self.time()

    async def measure(self, phase, limit=90):
        live = await self.until(lambda: self.a.connected("b"), limit)
        observed = await self.until(self.client.can_edit, limit)
        attempts = 0
        while True:
            attempts += 1
            try:
                await self.client.barrier()
                break
            except Unavailable:
                if self.time() > limit + observed:
                    raise
                await asyncio.sleep(.3)
        verified = self.time()
        self.assertEqual(self.client.journal.position(), self.position)
        self.assertEqual(self.client.state.voters, self.seats)
        self.assertFalse(self.client.journal.pending())
        result = dict(phase=phase, live=live, observed=observed, barrier=verified,
                      attempts=attempts, connections=dict(self.counts),
                      h2=getattr(self.a.background["b"][3], "http2", 0))
        print(json.dumps(result), flush=True)
        if args.check:
            if phase.startswith("restart") or phase in ("switch", "wifi"):
                self.assertEqual(self.counts["b-leaf"], 0)
            if phase in ("switch", "wifi"):
                self.assertLess(live, args.dial + 10)
            if phase.startswith("restart") or phase == "first":
                self.assertLess(observed - live, max(self.setup_budget, args.dial + 3))
            if phase == "rotation":
                self.assertLess(live, 3 * args.dial + 15)
        return result

    async def stalled_probe(self):
        """A timed-out read must neither supply the next result nor evict its live connection."""
        control = self.a.background["b"][3]
        foreground = control.timings["interactive"]
        before = len(foreground.samples["tcp"])
        two = getattr(foreground, "http2", 0)
        all_tcp = self.counts["b-tls"]
        nonces = set()
        request = self.a.file_request

        async def track(pk, *args, **kw):
            if pk == "b" and kw.get("control") == "interactive":
                packet = json.loads(kw["body"])
                self.assertEqual(packet["purpose"], "probe")
                self.assertNotIn(packet["nonce"], nonces)
                nonces.add(packet["nonce"])
            return await request(pk, *args, **kw)

        start = time.monotonic()
        blocked = asyncio.Event()
        release = asyncio.Event()
        receive = self.b.center.receive
        probes = 0

        async def pause_once(who, purpose, value):
            nonlocal probes
            if purpose == "probe":
                probes += 1
                if probes == 1:
                    blocked.set()
                    await release.wait()
            return await receive(who, purpose, value)

        tries = 0
        try:
            with (patch.object(self.b.center, "receive", pause_once),
                  patch.object(self.a, "file_request", track)):
                with self.assertRaises(Unavailable):
                    await self.client.barrier()
                timeout = time.monotonic() - start
                self.assertTrue(blocked.is_set())
                self.assertLess(timeout, 3.6)
                while True:
                    tries += 1
                    try:
                        await self.client.barrier()
                        break
                    except Unavailable:
                        if time.monotonic() - start > 45:
                            raise
                        await asyncio.sleep(.3)
                verified = time.monotonic() - start
                self.assertGreaterEqual(probes, 2)
                self.assertEqual(len(nonces), tries + 1)
                self.assertFalse(release.is_set())
                self.assertEqual(self.client.journal.position(), self.position)
                self.assertEqual(self.client.state.voters, self.seats)
                print(json.dumps(dict(phase="stalled", rejected=round(timeout, 3),
                                      fresh=round(verified - timeout, 3), nonces=len(nonces),
                                      foregroundDials=len(foreground.samples["tcp"]) - before,
                                      allNewDials=self.counts["b-tls"] - all_tcp,
                                      secondAttempts=tries, h2=getattr(foreground, "http2", 0)-two)), flush=True)
                if args.check:
                    self.assertEqual(tries, 1)
                    self.assertGreater(foreground.http2, two)
                    self.assertEqual(len(foreground.samples["tcp"]), before)
        finally:
            release.set()

    async def outage(self):
        await self.enable("b", False)
        await self.enable("c", False)
        self.started = time.monotonic()
        with self.assertRaises(Unavailable):
            await self.client.barrier()
        rejected = self.time()
        self.assertLess(rejected, 3.6)
        await self.until(lambda: not self.client.can_edit() and not self.a.connected("b"), 36)
        rows = self.a.devices()
        self.assertTrue(rows)
        self.assertFalse(any(row.get("online") for row in rows))
        self.assertFalse(self.client.can_edit())
        self.assertEqual(self.seats, self.client.state.voters)
        with self.assertRaises(Unavailable):
            await self.client.barrier()
        print(json.dumps(dict(phase="offline", rejected=rejected, offline=self.time(),
                              retained=len(rows), active=sum(bool(v.get("online")) for v in rows))), flush=True)
        self.started = time.monotonic()
        self.counts.clear()
        await self.enable("b", True)
        await self.measure("return")

    async def rotation(self):
        old = self.b.direct.pin
        await self.enable("b", False)
        await self.b.direct.close()
        await self.serve("b")
        self.assertNotEqual(self.b.direct.pin, old)
        self.started = time.monotonic()
        self.counts.clear()
        await self.enable("b", True)
        await self.until(lambda: self.a.visible.get("b") and self.a.visible["b"].direct
                         and self.a.visible["b"].direct.pin == self.b.direct.pin, 125)
        await self.measure("rotation")

    async def switch(self, *, keep_overlay=False):
        await self.stop_client()
        self.blocked.clear()
        self.use_old_link = True
        await self.start_client()
        await asyncio.wait_for(self.blocked.wait(), 5)
        await asyncio.sleep(.35)
        self.assertFalse(self.a.connected("b") or self.client.can_edit())
        self.use_old_link = False
        self.started = time.monotonic()
        if keep_overlay:
            self.a.update(self.hosts["a"].host, {})
            if hasattr(self.a, "uplink_changed"):
                self.a.uplink_changed()
        else:
            self.a.update(replace(self.hosts["a"].host, ip="100.64.0.76"), {})
        await self.measure("wifi" if keep_overlay else "switch", 85)

    async def watched_switch(self):
        # Only the NIC list and CLI output are synthetic. Exercise the actual
        # polling interval, expiry of inbound access, dial cancellation, TLS
        # and signed majority recovery. A slow status call must not block it.
        with patch.dict(os.environ, LABTENDER_DEMO="1"):
            import app
        self.assertTrue(app.demo)
        await self.stop_client()
        self.blocked.clear()
        self.use_old_link = True
        await self.start_client()
        await asyncio.wait_for(self.blocked.wait(), 5)
        host = self.hosts["a"].host
        wifi = "192.168.10.11"
        scans = []

        def addresses():
            def ip(addr):
                return SimpleNamespace(family=socket.AF_INET, address=addr)
            return dict(en0=[ip(wifi)], utun9=[ip(host.ip)])

        def status():
            scans.append(time.monotonic())
            if len(scans) > 1:
                time.sleep(3)  # watch_network calls this in its worker thread
            return dict(BackendState="Running", Peer={}, Self=dict(
                ID=host.id, UserID=host.owner, HostName=host.name, TailscaleIPs=[host.ip]))

        with (patch.object(app, "room", self.a), patch.object(app.psutil, "net_if_addrs", addresses),
              patch.object(mesh, "tail_status", status)):
            watcher = asyncio.create_task(app.watch_network())
            try:
                await self.until(lambda: app.tail_destination == host.ip, 3)
                self.assertFalse(self.a.connected("b") or self.client.can_edit())
                generation = getattr(self.a, "network_generation", 0)
                self.started = time.monotonic()
                wifi = "192.168.40.21"
                self.use_old_link = False
                await self.until(lambda: len(scans) >= 2, 15)
                detected = self.time()
                self.assertFalse(app.peers)
                if args.check:
                    self.assertLess(detected, 3)
                    self.assertEqual(self.a.network_generation, generation + 1)
                    self.assertEqual(app.tail_until, 0)
                result = await self.measure("watched")
                if args.check:
                    self.assertLess(result["live"], args.dial + 10)
                    self.assertEqual(self.counts["b-leaf"], 0)
                print(json.dumps(dict(phase="detection", seconds=detected, cliDelay=3)), flush=True)
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

    async def test_recovery(self):
        asyncio.get_running_loop().set_debug(False)
        if args.check:
            # A cancelled read is expected during a cut. An uncaught error
            # on the other end of that same TCP stream is a regression.
            self.enterContext(self.assertNoLogs("uvicorn.error", level="ERROR"))
        client, _, slow = await self.start()
        self.position = client.journal.position()
        self.seats = list(client.state.voters)
        self.assertEqual(len(self.seats), 3)
        self.servers = {k: port() for k in "bc"}
        self.incoming = set()
        release = asyncio.Event()
        await self.proxies()
        self.routes()
        self.workers = []
        for k in "bc":
            await self.serve(k)
            room = self.hosts[k].room
            payload = room.advertisement
            room.advertisement = lambda scope, fn=payload: dict(fn(scope), timestamp=time.time())
        receive = slow.receive

        async def lag(who, method, body):
            if method in ("offer", "probe"):
                try:
                    await asyncio.wait_for(release.wait(), 12)
                except TimeoutError:
                    pass
            return await receive(who, method, body)

        slow.receive = lag
        client.disconnect()
        clock = asyncio.create_task(self.refresh())
        try:
            for n in range(1 + args.rounds):
                await self.start_client()
                await self.measure("restart" + str(n) if n else "first")
                if n != args.rounds:
                    await self.stop_client()
            if args.stall_read:
                await self.stalled_probe()
            if not args.cold_only:
                await self.outage()
                await self.rotation()
                await self.switch()
                await self.switch(keep_overlay=True)
            if args.watch_switch:
                await self.watched_switch()
        finally:
            await self.stop_client()
            release.set()
            if self.incoming:
                await asyncio.wait_for(asyncio.gather(*self.incoming), 4)
            clock.cancel()
            await asyncio.gather(clock, return_exceptions=True)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
