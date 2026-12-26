"""Repeatable authenticated loopback Mesh drill. No discovery, real devices or user data.

Run from the repository root with the project interpreter. --source selects an
unmodified checkout for comparison. Only test fixture addresses are translated.
"""
import argparse
import asyncio
import contextlib
import importlib.util
import json
import math
import os
from pathlib import Path
import socket
import secrets
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

if __name__ != "__main__" or not __debug__:
    raise RuntimeError("Run as a standalone drill with assertions enabled")
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, default=Path.cwd())
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--toxiproxy", type=Path)
parser.add_argument("--nats", type=Path)
parser.add_argument("--layout", choices=["diamond", "chain", "direct"], default="diamond")
parser.add_argument("--view", action="store_true", help="capture the real built UI with Chromium")
parser.add_argument("--fleet", action="store_true", help="A1, X2D and Smart 2 Pro")
parser.add_argument("--mirror", action="store_true", help="a second monitor of the same physical A1")
parser.add_argument("--restart-broker", action="store_true", help="restart the viewer’s local NATS process")
parser.add_argument("--one-way", action="store_true", help="lose reverse polling, then the whole viewer link")
parser.add_argument("--checkpoint", action="store_true", help="isolate a voter and then the checkpoint coordinator")
parser.add_argument("--churn", action="store_true", help="alternate route failures under persistent weak links")
parser.add_argument("--pressure", action="store_true", help="a separate replica interruption drill")
parser.add_argument("--browser-outage", action="store_true", help="interrupt Chromium's link to its entry host")
parser.add_argument("--long-outage", action="store_true", help="also disconnect beyond the 180 s fast retry window")
parser.add_argument("--smoke", action="store_true")
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
if args.checkpoint and (not args.toxiproxy or args.view or args.nats or args.churn or args.one_way or args.smoke
                        or args.fleet or args.pressure or args.browser_outage or args.long_outage or args.mirror):
    parser.error("--checkpoint needs an independent --toxiproxy run")
if args.one_way and (args.layout != "diamond" or args.mirror or args.nats or args.churn or
                     args.pressure or args.browser_outage or args.long_outage or args.smoke):
    parser.error("--one-way uses the diamond layout without a mirror or broker")
if args.browser_outage and (not args.view or args.churn or args.pressure or args.smoke or args.long_outage):
    parser.error("--browser-outage is a separate --view drill")
if args.long_outage and (args.churn or args.pressure or args.smoke):
    parser.error("--long-outage extends the standard sequence only")
if args.restart_broker and not args.nats:
    parser.error("--restart-broker needs --nats")
if args.churn and (args.pressure or args.layout == "chain"):
    parser.error("--churn needs parallel routes via direct or diamond")
if args.pressure and args.layout != "diamond":
    parser.error("--pressure needs two independent peers (--layout diamond)")
args.out.mkdir(exist_ok=False, parents=True)
source = args.source.resolve()
sys.path[:0] = [str(source), str(source / "tests")]
os.environ["LABTENDER_DEMO"] = "1"

import httpx
import uvicorn
import mesh
from photo import Photo
from test_studio_center import Lab
from test_studio_devices import hardware, virtual
from shared_devices import fingerprint


def bind():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


def address():
    with bind() as sock:
        return "127.0.0.1:" + str(sock.getsockname()[1])


def dashboard(key, host):
    spec = importlib.util.spec_from_file_location("dashboard_" + key, source / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.room = host.room
    module.identity.update(host.local, name=host.host.name)
    host.dashboard = module.app
    return module


def percentile(seq, pct):
    return round(sorted(seq)[math.ceil(len(seq) * pct / 100) - 1], 3) if seq else None


class Drill(Lab):
    def process(self, name, cmd):
        log = self.enterContext((args.out / (name + ".log")).open("wb"))
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        self.addCleanup(stop)
        return proc

    async def start_proxy(self):
        self.toxi = None
        if not args.toxiproxy:
            assert args.smoke
            return
        endpoint = address()
        process = self.process("toxiproxy", [args.toxiproxy, "-host", "127.0.0.1",
                                            "-port", endpoint.split(":")[1], "-seed", "241226"])
        self.toxi = httpx.AsyncClient(base_url="http://" + endpoint, trust_env=False)
        self.addAsyncCleanup(self.toxi.aclose)
        for _ in range(100):
            assert process.poll() is None
            try:
                (await self.toxi.get("/version")).raise_for_status()
                return
            except httpx.ConnectError:
                await asyncio.sleep(.05)
        self.fail("Toxiproxy not ready")

    async def proxy(self, route, dest):
        if not self.toxi:
            return dest
        data = dict(name=route, listen=address(), upstream=dest)
        (await self.toxi.post("/proxies", json=data)).raise_for_status()
        return data["listen"]

    async def fault(self, route, action, **params):
        path = "/proxies/" + route
        if action == "clear":
            res = await self.toxi.delete(path + "/toxics/" + params["name"])
        elif action in ("off", "on"):
            res = await self.toxi.post(path, json=dict(enabled=action == "on"))
        else:
            stream = params.pop("stream", "downstream")
            name = action if stream == "downstream" else action + "-up"
            res = await self.toxi.post(path + "/toxics", json=dict(
                type=action, name=name, stream=stream, attributes=params))
        res.raise_for_status()

    async def edge(self, route):
        src, dst = (self.hosts[k] for k in route)
        sock = self.enterContext(bind())
        target = await self.proxy(route, "127.0.0.1:" + str(sock.getsockname()[1]))

        async def inbound(scope, receive, send):
            assert scope["type"] == "http"
            self.requests[route] += 1
            if args.pressure and "/manage/replica/" in scope["path"]:
                self.reads.append((route, scope["path"].split("/manage/replica/")[1],
                                   round(time.monotonic()-self.started, 3)))
            if scope["method"] != "GET" and not scope["path"].endswith(mesh.studio_store.RPC):
                self.writes.append(route)
                raise AssertionError("Unexpected mutation " + scope["path"])
            async def count(message):
                if message.get("status", 200) != 200:
                    print(route, scope["method"], scope["path"], message["status"], flush=True)
                self.volume[route] += len(message.get("body", b""))
                await send(message)
            await dst.inbound(dict(scope, server=(dst.host.ip, mesh.PORT),
                                   client=(src.host.ip, 50000)), receive, count)

        await self.serve(sock, inbound)
        self.ports[route] = "http://" + target

    async def serve(self, sock, inbound):
        class Server(uvicorn.Server):
            @contextlib.contextmanager
            def capture_signals(self):
                yield

        server = Server(uvicorn.Config(inbound, log_level="error", lifespan="off",
                                       proxy_headers=False, timeout_graceful_shutdown=1))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        async def close():
            server.should_exit = True
            await task
        self.addAsyncCleanup(close)
        while not server.started:
            if task.done():
                task.result()
                self.fail("Server stopped")
            await asyncio.sleep(.01)
    async def viewer(self):
        from starlette.applications import Starlette
        from starlette.responses import Response
        from starlette.staticfiles import StaticFiles

        static = Starlette() if args.view else None
        if static:
            static.mount("/", StaticFiles(directory=source / "dist", html=True))

        browser_addr = None

        async def read_only(scope, receive, send):
            # The transparent TCP proxy changes only the server-side port.
            # Keep the exact public loopback address for Host/Origin checks.
            if browser_addr and (b"host", browser_addr.encode()) in scope["headers"]:
                scope = dict(scope, server=("127.0.0.1", int(browser_addr.split(":")[1])))
            path = scope["path"]
            if scope["method"] != "GET":
                self.writes.append(path)
                return await Response(status_code=405)(scope, receive, send)
            if path in (mesh.OVERVIEW, "/api/v1/access", "/api/v1/events"):
                return await self.apps["d"].app(scope, receive, send)
            if static and not path.startswith("/api/"):
                return await static(scope, receive, send)
            return await Response(status_code=404)(scope, receive, send)

        sock = self.enterContext(bind())
        await self.serve(sock, read_only)
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        self.browser = httpx.AsyncClient(base_url=url, trust_env=False)
        self.addAsyncCleanup(self.browser.aclose)
        self.events = []
        self.stage = "starting", self.started
        self.jobs.append(asyncio.create_task(self.event_stream(), name="dashboard-SSE"))
        self.capture = None
        if args.view:
            if args.browser_outage:
                # Leave the independent HTTP and SSE observers on the host
                # side to distinguish a lost browser from a lost printer.
                browser_addr = await self.proxy("browser", url.removeprefix("http://"))
                url = "http://" + browser_addr
            log = self.enterContext((args.out / "browser.log").open("wb"))
            self.capture = proc = await asyncio.create_subprocess_exec(
                "node", str(Path(__file__).with_name("mesh_link_view.mjs")), url, str(args.out),
                "2" if args.fleet else "1",
                stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)

            async def stop():
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 10)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                self.assertEqual(proc.returncode, 0, "Check browser.log")
            self.addAsyncCleanup(stop)

    async def event_stream(self):
        # Measure arrival on the socket used by EventSource independently of
        # the 5 Hz read probe. Require a new source sample after reconnection.
        stream = self.enterContext((args.out / "sse.jsonl").open("w"))
        base, seq, views = None, 0, False
        async with self.browser.stream("GET", "/api/v1/events?delta=1", timeout=15) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                if line.startswith("event:"):
                    views = line == "event: views"
                elif not line:
                    views = False
                elif line.startswith("data: ") and not views:
                    base = mesh.merge_status(base, json.loads(line[6:]), seq)
                    seq += 1
                    name, start = self.stage
                    record = self.record(name, start, base["devices"])
                    self.events.append(record)
                    stream.write(json.dumps(record) + "\n")
                    stream.flush()

    async def start_nats(self):
        import studio_telemetry
        from studio_broker import fixtures
        # Two real NATS servers. Only the telemetry leaf connection crosses
        # the controlled link. Credentials and server configs live in the
        # disposable studio folders, never in test reports or command lines.
        hub, leaf, listen = address(), address(), address()
        proxy = await self.proxy("independent", listen)
        password = secrets.token_hex(24)
        server = f'listen: "{listen}", advertise: "{proxy}", authorization {{user: "drill", password: "{password}"}}'
        tls = fixtures(2, loopback=True)
        for k, addr, cred in zip("ad", (hub, leaf), tls["serials"].values(), strict=True):
            token = secrets.token_hex(24)
            host = self.hosts[k]
            folder = host.room.path.parent
            (folder / "ca.pem").write_text(tls["ca"])
            (folder / "leaf.pem").write_text(cred["leaf"])
            (folder / "leaf.key").write_text(cred["key"])
            options = (f'ca_file: "{folder / "ca.pem"}", cert_file: "{folder / "leaf.pem"}", '
                       f'key_file: "{folder / "leaf.key"}", handshake_first: true, timeout: 3')
            if k == "a":
                link = server + f', tls {{ {options}, verify: true }}'
            else:
                link = f'remotes: [{{url: "nats-leaf://drill:{password}@{proxy}", tls {{ {options} }} }}]'
            config = folder / "server.conf"
            config.write_text(f'listen: "{addr}"\nauthorization {{token: "{token}"}}\n'
                              f'leafnodes {{ {link} }}\n')
            proc = self.process("nats-" + k, [args.nats, "-c", config])
            if k == "d":
                self.broker = proc
            port = int(addr.split(":")[1])
            for _ in range(100):
                self.assertIsNone(proc.poll())
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.close()
                    await writer.wait_closed()
                    break
                except ConnectionRefusedError:
                    await asyncio.sleep(.05)
            (folder / "live-nats.json").write_text(json.dumps(dict(port=port, token=token)))
            live = host.room.live_readings = studio_telemetry.configured(host.room, folder)
            self.assertIsNotNone(live)
            self.jobs.append(asyncio.create_task(live.run(), name="nats-" + k))

    async def sample(self, k):
        host, app = self.hosts[k], self.apps[k]
        row, x2d, photo = app.fixtures()[:3]
        while True:
            now = time.time()
            rows = []
            if k == "a":
                self.printer.updated = self.printer.state_updated = now
                self.printer.updated_tick = self.printer.state_tick = time.monotonic()
                progress = 42 + int(time.monotonic()-self.started)//12
                row = dict(row, id="test", name="A1", nodeId=k*32, updated=now, online=True,
                           task="Gridfinity · 模块收纳盒", progress=progress, layer=progress * 2)
                rows.append(row)
                if args.fleet:
                    self.second.updated = self.second.state_updated = now
                    self.second.updated_tick = self.second.state_tick = time.monotonic()
                    self.photo.latest = now, self.photo.latest[1]
                    self.photo.updated_tick = time.monotonic()
                    rows.append(dict(x2d, id="x2d", name="X2D", nodeId=k*32, updated=now,
                                     state="PAUSE", progress=50, task="样件"))
                    rows.append(dict(photo, nodeId=k*32, updated=now))
            elif k == "b" and args.mirror:
                self.mirror.updated = self.mirror.state_updated = now
                self.mirror.updated_tick = self.mirror.state_tick = time.monotonic()
                progress = 42 + int(time.monotonic()-self.started)//12
                rows = [dict(row, id="backup", name="A1", nodeId=k*32, updated=now, online=True,
                             task="Gridfinity · 模块收纳盒", progress=progress, layer=progress*2)]
            host.room.last = app.last_tick = time.monotonic()
            app.sample = app.Collected(app.last_tick, devices=rows,
                                       timestamp=now, demo=True, system={})
            if hasattr(host.room, "feed"):
                host.room.feed.collected(app.sample)
            await asyncio.sleep(2)

    def record(self, name, start, devices):
        now = time.monotonic()
        rows = [d for d in devices if not d.get("alternateOf")]
        self.assertEqual(len(rows), len(self.models))
        self.assertEqual({d["model"] for d in rows}, self.models)
        identities = {d["model"]: d["entityId"] for d in rows}
        if not self.entities:
            self.entities = identities
        self.assertEqual(identities, self.entities)
        for row in rows:
            if not row["online"]:
                self.assertFalse(row.get("canReprint") or row.get("jobId"))
            self.assertFalse(row["online"] and row.get("telemetryOnly"))
        d = next(row for row in rows if row["model"] == "A1")
        frame = self.d.live_readings.frames.get(self.a.center.me) if args.nats else None
        passive = "nats" if args.nats else "passive"
        return dict(t=round(now-self.started, 3), phase=name, offset=round(now-start, 3),
                    independentAge=round(time.time()-frame["stamp"], 3) if frame else None,
                    sources={row["model"]: ("mesh" if row["online"] else
                             passive if row.get("telemetryOnly") else "last") for row in rows},
                    activePaths=sum(r["online"] for r in devices if r["model"] == "A1"),
                    online=d["online"], state=d["state"], progress=d.get("progress"),
                    last=d.get("lastState"), readOnly=d.get("telemetryOnly", False),
                    age=round(time.time()-d["updated"], 3) if d.get("updated") else None,
                    via=(d.get("meshVia") or "-")[:1], id=d["entityId"],
                    frame=(d.get("meshQuality") or {}).get("age"))

    async def observe(self, name, duration):
        start = time.monotonic()
        self.stage = name, start
        cpu = time.process_time()
        window = []
        while time.monotonic() - start < duration:
            for task in self.jobs:
                if task.done():
                    task.result()
                    self.fail("Worker stopped " + task.get_name())
            response = await self.browser.get(mesh.OVERVIEW)
            data = response.raise_for_status().json()
            record = self.record(name, start, data["devices"])
            self.trace.write(json.dumps(record) + "\n")
            window.append(record)
            captures = [(duration - 1, name)]
            if name == "silent":
                captures.append((6.5, "silent-6s"))
            if name.startswith("return"):
                captures.append((4, name + "-4s"))
            for after, tag in captures:
                if record["offset"] >= after and tag not in self.samples:
                    self.samples[tag] = data
                    if self.capture:
                        self.assertIsNone(self.capture.returncode, "Check browser.log")
                        self.capture.stdin.write((tag + "\n").encode())
                        await self.capture.stdin.drain()
            await asyncio.sleep(.2)
        self.trace.flush()
        ages = [r["age"] for r in window if r["online"]]
        seen = [r for r in window if r["online"] or r["readOnly"]]
        # Recovery requires a new source report collected after the fault ended.
        def new_sample(readings):
            return next((r["offset"] for r in readings if (r["online"] or r["readOnly"])
                         and r["age"] is not None and r["age"] <= r["offset"]), None)
        events = [r for r in self.events if r["phase"] == name]
        row = dict(phase=name, samples=len(window), live=len(ages), visible=len(seen),
                   unavailable=len(window)-len(seen), ageP95=percentile(ages, 95),
                   readOnlyAgeP95=percentile([r["age"] for r in seen if r["readOnly"]], 95),
                   firstNew=new_sample(seen), events=len(events), sseFirstNew=new_sample(events),
                   cpuSeconds=round(time.process_time()-cpu, 3), seconds=round(time.monotonic()-start, 3),
                   allVisible=sum("last" not in r["sources"].values() for r in window),
                   allStale=sum(set(r["sources"].values()) == {"last"} for r in window),
                   tail=window[-1]["state"], tailAge=window[-1]["age"])
        self.results[name] = row
        self.all_rows.extend(window)
        print(json.dumps(row), flush=True)
        if hasattr(self.d, "feed") and hasattr(self.d.feed, "timing"):
            (args.out / "timing.json").write_text(json.dumps(
                {k: list(h.room.feed.timing.events) for k, h in self.hosts.items()}))
        (args.out / "overviews.json").write_text(json.dumps(self.samples, ensure_ascii=False))
        (args.out / "metrics.json").write_text(json.dumps(dict(
            phases=self.results, requests=self.requests, bytes=self.volume, writes=self.writes), indent=2))

    async def asyncSetUp(self):
        if args.pressure:
            from print_history import History
            from replica_data import HISTORY
            self.enterContext(patch("test_mesh.History",
                                    side_effect=lambda path: History(path.with_name(HISTORY))))
        await super().asyncSetUp()

    async def checkpoint(self, clients):
        """Actual timers, HTTP sockets, signed RPCs and four temporary homes."""
        from studio_consensus import Journal, Unavailable
        from studio_event_fixture import make_events

        labels = dict(zip("abcd", clients, strict=True))
        routes = [k + p for k in labels for p in labels if k != p]
        voters = clients[0].state.voters.copy()
        lead, second, third = [k for k, s in labels.items() if s.me in voters]
        writer, = [s for s in clients if s.me not in voters]
        a, b, c = (labels[k] for k in (lead, second, third))
        start = time.monotonic()
        initial, epoch = a.state.slot, a.state.epoch
        uid, rows = make_events(writer, 257)
        for s in (a, b, c):
            for i in range(0, len(rows), 128):
                s.journal.events.ingest(rows[i:i+128], witness=writer.me)
        self.ports, self.writes = {}, []
        self.volume, self.requests = dict.fromkeys(routes, 0), dict.fromkeys(routes, 0)
        await self.start_proxy()
        for route in routes:
            await self.edge(route)
        for k, host in self.hosts.items():
            room = host.room
            room.transport = None
            room.url = lambda peer, path, k=k: self.ports[k+peer.id] + mesh.PREFIX + path
            room.client = lambda peer, timeout: httpx.AsyncClient(trust_env=False, timeout=timeout,
                headers={"Accept-Encoding": "identity", "Host": f"{peer.ip}:{mesh.PORT}"})

        async def pulse():
            while True:
                for host in self.hosts.values():
                    host.room.last = time.monotonic()
                await self.poll("abcd", turns=1)
                await asyncio.sleep(2)

        history = []
        def log(stage, **values):
            row = dict(stage=stage, elapsed=round(time.monotonic()-start, 3),
                       advanced=[s.state.slot-initial for s in (a, b, c, writer)],
                       pending=[s.journal.pending() for s in (a, b, c, writer)], **values)
            history.append(row)
            print(json.dumps(row), flush=True)
            (args.out / "checkpoints.json").write_text(json.dumps(history, indent=2))
            assert all(s.state.voters == voters and s.state.epoch == epoch and not s.state.attempts for s in clients)
            assert not self.writes

        async def certify(node, slot, limit):
            async with asyncio.timeout(limit):
                while node.state.slot < slot:
                    await node.sync(background=True)
                    if task := node.running.get("Checkpoint"):
                        await task
                    if node.journal.pending():
                        log("awaiting-recovery")
                    if node.state.slot < slot:
                        await asyncio.sleep(2)
            self.assertEqual(node.state.slot, slot)
            self.assertEqual(node.checkpoints.stats["committed"], 1)

        weak = lead + second
        await self.fault(weak, "latency", latency=200, jitter=40)
        await self.fault(weak, "latency", latency=80, jitter=15, stream="upstream")
        await self.fault(weak, "bandwidth", rate=32, stream="upstream")
        # Block every crossing. Removing just the direct edge still permits
        # an authenticated relay through the fourth member.
        cut = [r for r in routes if (r[0] in (lead, second)) != (r[1] in (lead, second))]
        for route in cut:
            await self.fault(route, "off")
        heartbeat = asyncio.create_task(pulse())
        try:
            await a.barrier()
            log("one-voter-unreachable", upstreamKBs=32, latencyMs=[80, 200])
            await certify(a, initial+1, 100)
            self.assertEqual(c.state.slot, initial)
            log("certified", **a.checkpoints.stats)
            for route in (weak, weak[::-1]):
                await self.fault(route, "off")
            for route in cut:
                if lead not in route:
                    await self.fault(route, "on")
            with self.assertRaises(Unavailable):
                await a.barrier()
            await a.sync(background=True)
            self.assertFalse(a.journal.pending())
            self.assertEqual(len(a.journal.events.sorted), 129)
            log("coordinator-offline", denied=True)
            await certify(b, initial+2, 55)
            self.assertEqual(a.state.slot, initial+1)
            self.assertEqual(c.state.slot, initial+2)
            log("successor", **b.checkpoints.stats)
            for route in routes:
                if lead in route:
                    await self.fault(route, "on")
            await self.poll("abcd", turns=1)
            await a.sync()
            await a.barrier()
            self.assertEqual(len(writer.journal.events.sorted), 1)
            await writer.checkpoint()
            await self.converge("abcd", count=1)
            self.assertEqual(len({s.journal.events.digest() for s in clients}), 1)
            for s in clients:
                replay = Journal(s.vault, s.channel.signer, s.log)
                self.assertEqual(replay.events.digest(), s.journal.events.digest())
                self.assertEqual(replay.state.records[uid]["revision"], 257)
                self.assertEqual(replay.state.slot, initial+3)
                self.assertFalse(replay.events.sorted)
            log("restored", replays=4, pinned=257, deviceWrites=len(self.writes))
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def test_network(self):
        asyncio.get_running_loop().set_debug(False)
        a, b, c, d = await self.start("abcd")
        if args.checkpoint:
            return await self.checkpoint((a, b, c, d))
        row = hardware()
        self.printer = virtual(row)
        a.config["devices"] = [row]
        a.printers[:] = [self.printer]
        self.entities = {}
        if args.fleet:
            x2d = dict(hardware("x2d", "ISOLATED02", "192.168.30.14"), name="X2D",
                       model="X2D", templateId="bambu-x2d")
            self.second = virtual(x2d)
            photo = dict(id="photo", host="192.168.30.13", name="照片打印机", model="Smart 2 Pro",
                         templateId="princiao-smart-2-pro", enabled=True,
                         ipp_uuid="16d380bd-095d-48a0-bc13-60390d331974")
            self.photo = Photo(photo)
            status = dict(state="IDLE", accepting=True, ribbon=45, errors=[], media="na_index-4x6_4x6in")
            self.photo.latest = (time.time(), status)
            self.photo.updated_tick = time.monotonic()
            self.photo.read_status = Mock(return_value=(status, self.photo.ipp_uuid,
                                                      {"document-format-supported": "image/jpeg"}))
            self.photo.stop = lambda: None
            a.config["devices"].extend([x2d, photo])
            a.printers.extend([self.second, self.photo])
        self.models = {row["model"] for row in a.config["devices"]}
        for peer in (b, c, d):
            peer.printers.clear()
        await a.devices.tick()
        await self.converge("abcd")
        for peer in (a, b, c, d):
            for configured in a.config["devices"]:
                self.assertIn(fingerprint(configured), peer.state.devices)
        if args.mirror:
            backup = dict(row, id="backup")
            self.mirror = virtual(backup)
            b.config["devices"] = [backup]
            b.printers[:] = [self.mirror]
            key = fingerprint(backup)
            await b.devices.fetch(key, b.state.devices[key])
            self.assertIsNotNone(b.devices.profile(key))
        edges = dict(diamond=["ab", "bd", "ac", "cd"], direct=["ad", "ab", "bd"],
                     chain=["ab", "bc", "cd"])[args.layout]
        routes = [r for edge in edges for r in (edge, edge[::-1])]
        self.ports, self.apps = {}, {}
        self.volume = dict.fromkeys(routes, 0)
        self.requests = dict.fromkeys(routes, 0)
        self.writes, self.jobs, self.reads = [], [], []
        self.all_rows, self.results, self.samples = [], {}, {}
        self.trace = self.enterContext((args.out / "trace.jsonl").open("w"))
        await self.start_proxy()
        if args.pressure:
            await self.replicas()
        for k, h in self.hosts.items():
            self.apps[k] = dashboard(k, h)
            if args.pressure and k in "bcd":
                from test_replication import project
                # The demo server has no OS update service. Supply the test
                # host's projected backup manifest and receipt instead.
                app = self.apps[k]
                original = app.dashboard_sample
                def sample(request, original=original, host=h):
                    data = original(request)
                    if mesh.CALLER in request.scope:
                        data = dict(data, host=project(host, request))
                    return data
                app.dashboard_sample = sample
            room = h.room
            room.transport = None
            room.update(h.host, {p: v.host for p, v in self.hosts.items() if k+p in routes})
            room.snapshots.clear()
            room.quality.clear()
            room.reachable.clear()
            room.studio.learned.clear()
            room.url = lambda peer, path, k=k: self.ports[k+peer.id] + mesh.PREFIX + path
            room.client = lambda peer, timeout, room=room: httpx.AsyncClient(trust_env=False, timeout=timeout,
                headers={"Accept-Encoding": "identity", "Host": f"{peer.ip}:{mesh.PORT}"}, verify=room.ssl_context)
        for route in routes:
            await self.edge(route)
        self.started = time.monotonic()
        async def finish():
            for task in self.jobs:
                task.cancel()
            await asyncio.gather(*self.jobs, return_exceptions=True)
        if args.nats:
            await self.start_nats()
        for k in self.hosts:
            self.jobs.append(asyncio.create_task(self.sample(k)))
        await asyncio.sleep(.1)
        for k, dest in routes:
            room = self.hosts[k].room
            self.jobs.append(asyncio.create_task(room.monitor(dest, lambda *_: None), name=k+dest))
        try:
            await self.viewer()
        finally:
            self.addAsyncCleanup(finish)
        await self.observe("warmup", 9)
        self.assertGreater(self.results["warmup"]["live"], 0)
        self.assertGreater(self.results["warmup"]["events"], 0)
        if args.mirror:
            self.assertTrue(any(r["activePaths"] == 2 for r in self.all_rows))
        if args.smoke:
            return
        if args.browser_outage:
            await self.fault("browser", "latency", latency=850, jitter=250)
            await self.fault("browser", "latency", stream="upstream", latency=260, jitter=60)
            await self.observe("browserWeak", 8)
            await self.fault("browser", "timeout", timeout=0)
            await self.observe("browserStalled", 18)
            await self.fault("browser", "off")
            await self.observe("browserDown", 14)
            for effect in ("timeout", "latency", "latency-up"):
                await self.fault("browser", "clear", name=effect)
            await self.fault("browser", "on")
            await self.observe("returnBrowser", 15)
            if args.check:
                for phase, value in self.results.items():
                    if phase != "warmup":
                        self.assertEqual(value["allVisible"], value["samples"], phase)
        elif args.pressure:
            await self.pressure()
        elif args.one_way:
            await self.one_way()
        elif args.churn:
            await self.churn()
        else:
            await self.sequence()
        self.assertEqual(len({r["id"] for r in self.all_rows + self.events}), 1)
        self.assertEqual(self.writes, [])
        self.printer.client.publish.assert_not_called()
        if args.mirror:
            self.mirror.client.publish.assert_not_called()
        if args.fleet:
            self.second.client.publish.assert_not_called()

    async def replicas(self):
        from replica_data import CHUNK, sha
        from test_replication import mount
        self.blobs = {}
        for k in "bcd":
            host = self.hosts[k]
            if k != "d":
                raw = os.urandom(3 * CHUNK + 123)
                self.blobs[k] = sha(raw)
                with host.db.db as db:
                    db.execute("INSERT INTO slice_files VALUES(?,?)", (sha(raw), raw))
            sync = mount(host, host.room.path.parent)
            await sync.scan()
            self.assertIsNotNone(sync.snapshot)

    async def pressure(self):
        from replica_data import CHUNK, sha
        sync = self.d.replication
        # Equal location priority. Order the slow host first in both builds
        # independently of randomly generated membership keys.
        self.d.state["links"] = dict(sorted(self.d.links.items()))
        await self.fault("db", "bandwidth", rate=128)
        await self.fault("db", "latency", latency=100, jitter=50)
        start = time.monotonic()
        # Keep the production scheduler running, even during the partition.
        self.jobs.append(asyncio.create_task(sync.run(), name="replication"))
        await self.observe("firstCopy", 3)
        first = sync.receipt("c")
        host = self.hosts["c"]
        first_revision = host.room.replication.snapshot.revision
        extra = os.urandom(16 * 1024)
        with host.db.db as db:
            db.execute("INSERT INTO slice_files VALUES(?,?)", (sha(extra), extra))
        await host.room.replication.scan()
        second_revision = host.room.replication.snapshot.revision
        self.assertNotEqual(first_revision, second_revision)
        await self.observe("loaded", 10)
        phases = {k: sync.receipt(k).get("phase") for k in "bc"}
        reached = [first.get("version") == first_revision, sync.receipt("c").get("version") == second_revision]
        part = sync.store.blob(self.blobs["b"]).with_suffix(".part")
        size = part.stat().st_size if part.exists() else 0
        print("before interruption", phases, size, "revisions", reached, flush=True)
        await self.fault("db", "off")
        await self.fault("bd", "off")
        await self.observe("replicaCut", 15)
        interrupted = sync.receipt("b").get("phase")
        for name in ("latency", "bandwidth"):
            await self.fault("db", "clear", name=name)
        await self.fault("db", "on")
        await self.fault("bd", "on")
        restored = round(time.monotonic()-self.started, 3)
        await self.observe("replicaReturn", 17)
        self.assertTrue(self.d.connected("b"))
        result = {k: sync.receipt(k) for k in "bc"}
        report = dict(digests=self.blobs, reads=self.reads, before=phases, partial=size,
                      interrupted=interrupted, restored=restored, revisions=reached,
                      seconds=round(time.monotonic()-start, 3), result=result)
        (args.out / "replicas.json").write_text(json.dumps(report, indent=2))
        print("replicas", interrupted, {k: v.get("phase") for k,v in result.items()}, flush=True)
        if args.check:
            self.assertEqual(reached, [True, True])
            self.assertEqual(sync.store.blob(sha(extra)).read_bytes(), extra)
            self.assertEqual(phases, {"b": "syncing", "c": "current"})
            self.assertEqual(size, CHUNK)
            self.assertIn(interrupted, {"pending", "offline"})
            for k, digest in self.blobs.items():
                self.assertTrue(result[k]["recoverable"])
                self.assertEqual(sha(sync.store.blob(digest).read_bytes()), digest)
            offsets = [int(path.split("/")[1]) for route, path, _ in self.reads
                       if route == "db" and path.startswith(self.blobs["b"] + "/")]
            self.assertEqual(offsets, [0, CHUNK, CHUNK, CHUNK*2, CHUNK*3])
            for phase in ("firstCopy", "loaded", "replicaCut", "replicaReturn"):
                self.assertEqual(self.results[phase]["allVisible"], self.results[phase]["samples"])

    async def churn(self):
        # All connections to the viewer have two-way delay. Alternate which
        # route fails, allowing the broken path to catch up before the next cut.
        links = ["da", "db"] if args.layout == "direct" else ["db", "dc"]
        for link in links:
            await self.fault(link, "latency", latency=1300, jitter=400)
            await self.fault(link, "latency", stream="upstream", latency=450, jitter=100)
            await self.fault(link, "bandwidth", rate=8)
        await self.observe("constrained", 14)
        for n, link in enumerate(links * 3):
            name = "churn" + str(n)
            if n < 2:
                await self.fault(link, "timeout", timeout=0)
                await self.observe(name, 14)
                await self.fault(link, "clear", name="timeout")
            else:
                await self.fault(link, "off")
                await self.fault(link[::-1], "off")
                await self.observe(name, 14)
                await self.fault(link, "on")
                await self.fault(link[::-1], "on")
            await self.observe("heal" + str(n), 12)
        if args.check:
            for phase, row in self.results.items():
                if phase != "warmup":
                    self.assertEqual(row["allVisible"], row["samples"], phase)
                    self.assertIsNotNone(row["sseFirstNew"], phase)
                    self.assertLess(row["ageP95"], 6, phase)

    async def one_way(self):
        # D can read B and C, both of which can still poll the device owner
        # A. Break only the independent streams initiated in the other direction.
        links = ("bd", "cd")
        for edge in links:
            await self.fault(edge, "off")
        await self.observe("reverseCut", 24)
        for edge in links:
            await self.fault(edge[::-1], "latency", latency=550, jitter=175)
            await self.fault(edge[::-1], "bandwidth", rate=16)
        await self.observe("onlyOutbound", 25)
        state = {k+p: self.hosts[k].room.connected(p) for k,p in self.requests}
        (args.out / "links.json").write_text(json.dumps(state))
        for edge in links:
            self.assertFalse(state[edge])
            self.assertTrue(state[edge[::-1]])
            self.assertTrue(state[edge[0]+"a"])
            self.assertEqual(self.hosts[edge[0]].room.studio.advertise("d")["hosts"], [])
        # Neither the route table nor command selection gets a new path.
        self.assertNotIn("a"*32, self.d.studio.indirect())
        self.assertIsNone(self.d.replica_target("a"))
        for edge in links:
            await self.fault(edge[::-1], "off")
        await self.observe("fullyDown", 19)
        for edge in links:
            await self.fault(edge[::-1], "on")
        await self.observe("returnReadOnly", 18)
        for edge in links:
            for name in ("latency", "bandwidth"):
                await self.fault(edge[::-1], "clear", name=name)
            await self.fault(edge, "on")
        await self.observe("returnBoth", 16)
        if args.check:
            for phase in ("onlyOutbound", "returnReadOnly", "returnBoth"):
                self.assertIsNotNone(self.results[phase]["sseFirstNew"], phase)
            self.assertEqual(self.results["onlyOutbound"]["allVisible"],
                             self.results["onlyOutbound"]["samples"])
            for row in self.all_rows + self.events:
                if row["phase"] == "onlyOutbound" or row["phase"] == "returnReadOnly" and row["offset"] > 10:
                    self.assertEqual(set(row["sources"].values()), {"passive"})
                    self.assertEqual(row["activePaths"], 0)
                    self.assertLess(row["age"], 10)
                if row["phase"] == "fullyDown" and row["offset"] >= 10:
                    self.assertEqual(set(row["sources"].values()), {"last"})
                    self.assertIsNotNone(row["progress"])
                if row["phase"] == "returnBoth" and row["offset"] > 10:
                    self.assertEqual(set(row["sources"].values()), {"mesh"})

    async def sequence(self):
        primary = "cd" if args.layout == "chain" else "ad" if args.layout == "direct" else "bd"
        other = {"chain": [], "diamond": ["cd"], "direct": ["bd"]}[args.layout]
        for edge in (primary, *other):
            await self.fault(edge[::-1], "latency", latency=550, jitter=175)
            await self.fault(edge[::-1], "bandwidth", rate=16)
        await self.observe("weak", 14)
        await self.fault(primary[::-1], "timeout", timeout=0)
        await self.observe("silent", 16)
        await self.fault(primary[::-1], "clear", name="timeout")
        await self.observe("resumed", 9)
        for edge in (primary, *other):
            for name in ["latency", "bandwidth"]:
                await self.fault(edge[::-1], "clear", name=name)
        intervals = (5, 15, 35, 210) if args.long_outage else (5, 15, 35)
        for seconds in intervals:
            if args.nats:
                await self.fault("independent", "off")
            for edge in (primary, *other):
                for route in (edge, edge[::-1]):
                    await self.fault(route, "off")
            await self.observe("outage" + str(seconds), seconds)
            for edge in (primary, *other):
                for route in (edge, edge[::-1]):
                    await self.fault(route, "on")
            if args.nats:
                await self.fault("independent", "on")
            await self.observe("return" + str(seconds), 25 if seconds > 180 else 15)
        if args.nats:
            await self.fault("independent", "off")
            await self.observe("brokerLost", 12)
            # A NATS leaf may learn alternate advertised addresses. Prove
            # that this fault actually stopped independent delivery.
            last = self.hosts["d"].room.live_readings.frames.get(self.a.center.me)
            self.assertIsNotNone(last)
            self.assertGreater(time.time() - last["stamp"], 10)
            await self.fault("independent", "on")
            await self.observe("brokerReturned", 8)
            current = self.hosts["d"].room.live_readings.frames.get(self.a.center.me)
            self.assertIsNotNone(current)
            self.assertLess(time.time() - current["stamp"], 4)
            if args.restart_broker:
                self.broker.terminate()
                await asyncio.to_thread(self.broker.wait, 5)
                await self.observe("brokerStopped", 12)
                self.assertEqual(self.results["brokerStopped"]["allStale"], 0)
                frames = self.d.live_readings.frames
                self.assertGreater(time.time() - frames[self.a.center.me]["stamp"], 10)
                self.broker = self.process("nats-restart", self.broker.args)
                await self.observe("brokerRestarted", 10)
                self.assertIsNone(self.broker.poll())
                self.assertLess(time.time() - frames[self.a.center.me]["stamp"], 4)
                first = next(r["offset"] for r in self.all_rows if r["phase"] == "brokerRestarted"
                             and r["independentAge"] is not None and r["independentAge"] <= r["offset"])
                print("first new independent reading after restart", first, flush=True)
                if args.check:
                    self.assertLessEqual(first, 5)
        if args.check:
            for interval in intervals:
                for metric in ("firstNew", "sseFirstNew"):
                    value = self.results["return" + str(interval)][metric]
                    self.assertIsNotNone(value, (interval, metric))
                    self.assertLessEqual(value, 22 if interval > 180 else 5, (interval, metric))
            if other or args.nats:
                self.assertEqual(self.results["silent"]["unavailable"], 0)
                self.assertEqual(self.results["silent"]["allVisible"], self.results["silent"]["samples"])
            if args.nats:
                self.assertEqual(self.results["brokerLost"]["unavailable"], 0)
                if not other:
                    self.assertTrue(any(r["readOnly"] and r["age"] < 3 for r in self.all_rows
                                        if r["phase"] == "silent" and r["offset"] > 12))
            for record in self.all_rows + self.events:
                if record["phase"].startswith("outage") and record["offset"] >= 10:
                    self.assertFalse(record["online"] or record["readOnly"])
                    self.assertEqual(set(record["sources"].values()), {"last"})
                    self.assertIsNotNone(record["progress"])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
