"""Delayed overlay reconnect and signed stream renewal on real loopback TLS.

Use --source on two isolated trees. No NIC discovery, host configuration,
real devices or mutations. Only the delay before a new TCP dial is injected.
"""
import argparse
import asyncio
from contextlib import suppress
from dataclasses import replace
import ipaddress
import json
from pathlib import Path
import socket
import sys
import time
from unittest.mock import patch
import zlib

import httpcore
from fastapi import FastAPI, Request
from starlette.responses import StreamingResponse


async def drill(args):
    sys.path[:0] = [str(args.source.resolve()), str(args.source.resolve() / "tests")]
    import lan_mesh
    import mesh
    from test_direct_mesh import Routes
    from test_mesh import B, choice

    fixture = Routes()
    fixture.setUp()
    target = None
    monitor = None
    try:
        fixture.enable()
        await fixture.pair()
        left, right = fixture.left, fixture.right
        pk, = left.links
        left.surge_until = time.monotonic() + 180
        left.transport = None
        left.clear_direct()
        right.clear_direct()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with patch("lan_mesh.PORT", port), patch("mesh.NET", ipaddress.ip_network("127.0.0.0/8")):
            target = right.direct
            await target.open()
            right.tail = replace(B, ip="127.0.0.1")
            target.overlay = right.tail.ip
            target.local = lambda _: None
            hint = choice(left.status()["peers"][0], "overlay")
            left.change(dict(hint, ip=target.overlay))
            if not args.cold:
                await left.probe_overlay(pk)
                assert left.visible[pk].overlay
            samples, dials, accepted, bootstraps = [], [], [], []
            interrupted = []
            start = time.monotonic()
            original = httpcore.AnyIOBackend.connect_tcp
            direct = asyncio.open_connection

            async def bootstrap(host, remote, **kw):
                assert host == "127.0.0.1" and remote == port
                bootstraps.append(round(time.monotonic() - start, 3))
                await asyncio.sleep(args.dial)
                return await direct(host, remote, **kw)

            streams = 0
            sign = left.sign
            stamps = set()

            async def dial(backend, *a, **kw):
                host = kw.get("host", a[0] if a else "")
                assert host in ("127.0.0.1", b"127.0.0.1")
                dials.append(round(time.monotonic()-start, 3))
                attempt = len(dials)
                await asyncio.sleep(args.dial)
                if args.fail_renewal and attempt == 2:
                    raise httpcore.ConnectError("synthetic lost replacement")
                return await original(backend, *a, **kw)

            def signed(*a, **kw):
                data = sign(*a, **kw)
                assert data["x-lab-stamp"] not in stamps
                stamps.add(data["x-lab-stamp"])
                return data

            fixture.b.dashboard = FastAPI()

            @fixture.b.dashboard.get(mesh.OVERVIEW)
            async def status(request: Request):
                nonlocal streams
                assert mesh.TUNNEL in request.scope and request.scope[mesh.TUNNEL]()
                streams += 1
                ident = streams
                accepted.append(round(time.monotonic()-start, 3))

                async def events():
                    encoder = mesh.StatusEncoder(True, relay=True)
                    i = 0
                    while request.scope[mesh.TUNNEL]():
                        assert request.method == "GET"
                        if ident == 1 and ((args.drop and i == 5) or (args.handoff and i == 18)):
                            return
                        if ident == 1 and args.silence and i == 4:
                            await asyncio.sleep(args.silence)
                        now = time.time()
                        data = dict(timestamp=now, devices=[dict(id="test", name="A1", online=True,
                                    errors=[], panels=[], stream=ident, **fixture.b.local)])
                        body = zlib.compress(encoder.encode(data), 1)
                        yield len(body).to_bytes(4, "big") + body
                        i += 1
                        await asyncio.sleep(2)

                headers = {"content-type": mesh.FEED, "x-lab-delta": "1"}
                if (args.drop or args.handoff) and ident == 1:
                    headers["connection"] = "close"
                return StreamingResponse(events(), headers=headers)

            # Simulate a recently interrupted route. An old sample must not
            # become current during the dial, even if TCP eventually succeeds.
            left.quality[pk] = dict(seen=start-18, stamp=time.time()-18, delay=0, gaps=0)
            left.reachable.pop(pk, None)
            with (patch.object(httpcore.AnyIOBackend, "connect_tcp", dial),
                  patch.object(left, "sign", signed), patch.object(asyncio, "open_connection", bootstrap)):
                async def reconnect():
                    while True:
                        probe = None
                        try:
                            if not left.trusted(pk):
                                if args.cold and hasattr(left, "openings"):
                                    probe = asyncio.create_task(left.probe_overlay(pk, True))
                                    while not probe.done() and pk not in left.openings:
                                        await asyncio.sleep(.02)
                                    if probe.done():
                                        await probe
                                else:
                                    await left.probe_overlay(pk)
                            if left.trusted(pk):
                                await left.monitor(pk, lambda *_: None)
                        finally:
                            if probe:
                                probe.cancel()
                                await asyncio.gather(probe, return_exceptions=True)
                        await asyncio.sleep(.5)

                monitor = asyncio.create_task(reconnect())
                previous = None
                while time.monotonic()-start < args.seconds:
                    left.last = right.last = time.monotonic()
                    if monitor.done():
                        await monitor
                        break
                    seen = left.quality.get(pk, {}).get("seen")
                    if seen and seen > start and seen != previous:
                        samples.append([round(seen-start,3), left.snapshots[pk][0]["stream"]])
                        previous = seen
                    if seen and seen < start:
                        assert not left.connected(pk)
                    if seen and seen > start and left.quality[pk].get("interrupted"):
                        interrupted.append(round(time.monotonic()-seen, 3))
                        for dashboard in (False, True):
                            devices = left.devices(dashboard=dashboard)
                            assert devices and all(not row.get("online") and not row.get("canReprint")
                                                   and not row.get("jobId") for row in devices)
                    await asyncio.sleep(.1)
                monitor.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor
                monitor = None
                # Let ASGI observe the socket close before tearing down its loop.
                await asyncio.sleep(.15)
            result = dict(elapsed=round(time.monotonic()-start,3), delay=args.dial, seconds=args.seconds,
                          bootstraps=bootstraps, drop=args.drop, handoff=args.handoff, fail_renewal=args.fail_renewal, connections=dials,
                          accepted=accepted, frames=samples, fresh=len(samples), signed=len(stamps), silence=args.silence,
                          staleChecks=len(interrupted), firstStale=interrupted[0] if interrupted else None,
                          biggestGap=round(max((b[0]-a[0] for a,b in zip(samples, samples[1:])), default=0), 3))
            print(json.dumps(result), flush=True)
            if args.check:
                if args.cold:
                    assert samples and samples[0][0] < args.dial + 2
                    assert len(bootstraps) == 1 and abs(dials[0] - bootstraps[0]) < .5
                    assert len(dials) == len(stamps) == 1
                else:
                    assert samples and samples[0][0] < args.dial+2
                if args.drop or args.silence or args.seconds > 43 + args.dial:
                    assert len({s[1] for s in samples}) >= 2
                if args.fail_renewal:
                    assert len(dials) >= 3 and len(stamps) == len(dials)
                if args.silence:
                    assert len(dials) == 2 and len(stamps) == 2
                    assert interrupted and 7.9 <= interrupted[0] < 8.5
                    assert result["biggestGap"] < min(args.silence + 2, 8 + args.dial) + 1
                elif args.handoff:
                    assert len(dials) == len(stamps) == 2 and result["biggestGap"] < 8
                elif args.drop:
                    assert len(dials) >= 2
                else:
                    assert result["biggestGap"] < 5 and samples[-1][0] > args.seconds-4
    finally:
        if monitor is not None:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if target:
            await target.close()
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--dial", type=float, default=9)
    parser.add_argument("--seconds", type=int, default=66)
    parser.add_argument("--cold", action="store_true", help="also delay certificate fetch and pinned challenge")
    parser.add_argument("--drop", action="store_true")
    parser.add_argument("--handoff", action="store_true", help="close the original during the 9s renewal dial")
    parser.add_argument("--fail-renewal", action="store_true")
    parser.add_argument("--silence", type=float, default=0,
                        help="extra seconds with no frames, starting after the fourth frame")
    parser.add_argument("--check", action="store_true")
    asyncio.run(drill(parser.parse_args()))
