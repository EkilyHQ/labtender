"""Signed membership surveys across a slow TLS overlay, with isolated hosts."""
import argparse
import asyncio
from dataclasses import replace
import hashlib
import ipaddress
import json
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpcore

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, default=Path.cwd())
parser.add_argument("--dial", type=float, default=9)
parser.add_argument("--seconds", type=int, default=45)
parser.add_argument("--page-delay", type=float, default=0, help="Extra delay returning a signed data page")
parser.add_argument("--isolation", action="store_true", help="Hold prewarm, surveys and log repair across a fresh ballot read")
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
sys.path[:0] = [str(args.source.resolve()), str(args.source.resolve() / "tests")]
import lan_mesh
import mesh
import studio_members
from studio_consensus import Unavailable
import test_studio_center
from test_direct_mesh import Loopback
from test_mesh import choice
from studio_catalog import row_id


class Trial(test_studio_center.Lab):
    async def pair(self):
        client, server = await self.start("ab")
        a, b = self.a, self.b
        pk = client.peer(server.me)
        net = ipaddress.ip_network("127.0.0.0/8")
        private = mesh.NET

        class TestNetworks:
            def __contains__(self, ip):
                return ip in net or ip in private

        self.enterContext(patch.object(mesh, "NET", TestNetworks()))
        self.enterContext(patch.object(studio_members, "OVERLAY", TestNetworks()))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.enterContext(patch.object(lan_mesh, "PORT", port))
        for key in "ab":
            host = self.hosts[key]
            host.room.transport = None
            direct = host.room.direct = Loopback(host.room, {}, host.inbound)
            host.room.change(dict(action="overlayOnly"))
            direct.alive = True
            _, direct.der = lan_mesh.credentials()
            direct.pin = hashlib.sha256(direct.der).hexdigest()
        a.surge_until = time.monotonic() + 180
        a.update(self.hosts["a"].host, {})
        b.direct.overlay = "127.0.0.1"
        b.direct.local = lambda _: None
        b.update(replace(self.hosts["b"].host, ip=b.direct.overlay), {})
        await b.direct.open()
        self.addAsyncCleanup(b.direct.close)
        hint = choice(next(p for p in a.status()["peers"] if p["id"] == pk), "overlay")
        a.change(dict(hint, ip=b.direct.overlay))
        await a.probe_overlay(pk)
        self.assertTrue(a.visible[pk].overlay)
        self.assertTrue(await a.pull(pk))
        self.assertIsNotNone(await client.call(server.me, "offer", client.consent))
        return client, server, pk

    @unittest.skipUnless(args.isolation, "run with --isolation")
    async def test_isolation(self):
        client, server, pk = await self.pair()
        position = client.journal.position()
        self.assertEqual(set(client.state.voters), {client.me, server.me})
        client.last_majority = 0
        entered, release, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        received = []
        receive = server.receive
        slow = False

        async def incoming(who, purpose, body):
            self.assertIn(purpose, ("probe", "offer", "page"))
            received.append(purpose)
            answer = await receive(who, purpose, body)
            if len(received) == 1 or purpose != "probe":
                entered.set()
                await release.wait()
            elif slow:
                await finish.wait()
            return answer

        self.enterContext(patch.object(server, "receive", incoming))
        monitor = asyncio.create_task(self.a.monitor(pk, lambda *_: None))
        tasks = []
        try:
            await asyncio.wait_for(entered.wait(), 3)
            self.assertEqual(received, ["probe"])
            tasks = [asyncio.create_task(client.call(server.me, method, body, timeout=8))
                     for method, body in (("offer", client.consent), ("offer", client.consent),
                                          ("page", dict(position=position)))]
            await asyncio.sleep(.15)
            start = time.monotonic()
            try:
                await client.barrier()
            except Unavailable:
                passed = False
            else:
                passed = True
            elapsed = time.monotonic() - start
            stalled = received.copy()
            active = self.a.background[pk][3].active
            release.set()
            replies = await asyncio.gather(*tasks)
            # Even a successful, recent probe must never mask a slow voter.
            slow = True
            start = time.monotonic()
            with self.assertRaises(Unavailable):
                await client.barrier()
            timeout = time.monotonic() - start
            finish.set()
            await asyncio.sleep(.1)
            self.assertEqual(client.journal.position(), server.journal.position())
            self.assertEqual(position, client.journal.position())
            print(json.dumps(dict(barrier=passed, seconds=round(elapsed, 4), active=active, stalled=stalled,
                                  slowRejected=round(timeout, 4), unchanged=True)), flush=True)
            if args.check:
                self.assertTrue(passed)
                self.assertLess(elapsed, 3)
                self.assertEqual(active, 4)
                self.assertCountEqual(stalled, ["probe", "probe", "offer", "offer", "page"])
                self.assertTrue(all(r and r["position"] == position for r in replies))
                self.assertLess(timeout, 3.4)
        finally:
            finish.set()
            release.set()
            for task in [monitor, *tasks]:
                task.cancel()
            await asyncio.gather(monitor, *tasks, return_exceptions=True)

    @unittest.skipIf(args.isolation, "running isolation drill")
    async def test_survey(self):
        client, server, pk = await self.pair()
        a, b = self.a, self.b
        # One missing signed catalogue entry, no notification or ballots.
        uid = row_id(server.log.group, "mark", 1)
        entry = dict(id=uid, type="directory", value=dict(holds={}),
                     observed=123, previous=0, scope="studio", files=[], deleted=False)
        with patch.object(server, "call", AsyncMock(return_value=None)):
            await server.catalog.commit([entry], "3"*64)
        self.assertNotEqual(client.journal.events.digest(), server.journal.events.digest())
        self.assertEqual(client.journal.position(), server.journal.position())
        client.last_majority = 0
        client.progress.clear()
        self.assertFalse(client.can_edit())

        dial = httpcore.AnyIOBackend.connect_tcp
        dials, sends, received, matched = [], [], [], []
        origin = time.monotonic()

        def elapsed():
            return round(time.monotonic() - origin, 3)

        async def connect(backend, *params, **kw):
            host = kw.get("host", params[0] if params else "")
            assert host in ("127.0.0.1", b"127.0.0.1")
            dials.append(elapsed())
            await asyncio.sleep(args.dial)
            return await dial(backend, *params, **kw)

        receive = server.receive

        async def incoming(who, purpose, body):
            self.assertIn(purpose, ("offer", "probe", "data-page"))
            received.append((elapsed(), purpose))
            answer = await receive(who, purpose, body)
            if purpose == "data-page" and args.page_delay:
                await asyncio.sleep(args.page_delay)
            return answer

        send = client.call

        async def outgoing(who, purpose, body, **kw):
            sends.append((elapsed(), purpose))
            return await send(who, purpose, body, **kw)

        self.enterContext(patch.object(httpcore.AnyIOBackend, "connect_tcp", connect))
        self.enterContext(patch.object(client, "call", outgoing))
        self.enterContext(patch.object(server, "receive", incoming))
        self.enterContext(patch.object(client, "services", []))
        monitor = asyncio.create_task(a.monitor(pk, lambda *_: None))
        cycle = None
        checks = []
        caught_up = None
        try:
            await asyncio.sleep(.03)
            cycle = asyncio.create_task(client.run())
            last = 0
            while elapsed() < args.seconds:
                a.last = b.last = time.monotonic()
                self.assertFalse(monitor.done())
                self.assertFalse(cycle.done())
                if client.last_majority != last:
                    last = client.last_majority
                    matched.append(elapsed())
                checks.append(client.can_edit())
                if caught_up is None and client.journal.events.digest() == server.journal.events.digest():
                    caught_up = elapsed()
                await asyncio.sleep(.1)
            completed = client.journal.events.digest()
            expected = server.journal.events.digest()
            verified = False
            if client.can_edit():
                try:
                    await client.barrier()
                except Unavailable:
                    pass
                else:
                    verified = True
        finally:
            for t in monitor, cycle:
                if t:
                    t.cancel()
                    await asyncio.gather(t, return_exceptions=True)
        print(json.dumps(dict(dial=args.dial, pageDelay=args.page_delay, seconds=args.seconds, dials=dials, sends=sends, received=received,
                              matched=matched, caughtUp=caught_up, fresh=sum(checks), total=len(checks), barrier=verified)), flush=True)
        if args.check:
            self.assertTrue(matched)
            self.assertIsNotNone(caught_up)
            self.assertEqual(completed, expected)
            self.assertTrue(verified)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
