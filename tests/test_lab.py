import asyncio
import json
import zlib
import os
import time
import unittest
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["LABTENDER_DEMO"] = "1"
import app
import httpx
import mesh
import serve
from fastapi import Request, Response
from printers import Printer, normalize
from fastapi.testclient import TestClient


class DashboardTransport(unittest.IsolatedAsyncioTestCase):
    async def test_wifi_change_wakes_overlay_even_when_tail_address_is_unchanged(self):
        here = SimpleNamespace(ip="100.90.1.2")
        before = {here.ip: "tailscale0", "192.168.10.9": "en0"}
        after = {here.ip: "tailscale0", "192.168.40.7": "en0"}
        self.assertEqual(app.uplinks(before),
                         app.uplinks(before | {"127.0.0.1": "lo0", "10.9.1.4": "utun7"}))
        previous = (before, {}, "Running", here, {})
        current = (after, {}, "Running", here, {})
        room = Mock()
        waits = []

        async def pause(seconds):
            waits.append(seconds)
            if len(waits) > 1:
                raise asyncio.CancelledError

        def status():
            if not room.update.called:
                return previous
            room.uplink_changed.assert_called_once_with()
            self.assertEqual(app.tail_until, 0)
            return current

        with (patch.multiple(app, local={}, peers={}, tail_state=None, tail_destination=None, tail_until=0,
                             room=room, network=status),
              patch.object(app, "local_addresses", return_value=after),
              patch.object(asyncio, "sleep", pause), self.assertRaises(asyncio.CancelledError)):
            await app.watch_network()
        self.assertEqual(waits, [.5, .5])
        room.uplink_changed.assert_called_once_with()
        self.assertEqual(room.update.call_count, 2)

    async def test_dashboard_sample_age_uses_collector_not_http_arrival_time(self):
        state = app.Collected(time.monotonic()-8, timestamp=time.time()+1, devices=[])
        with patch.multiple(app, sample=state,
                            healthy=lambda: True, dashboard_sample=lambda _: state):
            response = Response()
            self.assertEqual(await app.overview(self.request(), response), state)
            self.assertGreaterEqual(float(response.headers["x-lab-sample-age"]), 8)
            peer = Response()
            await app.overview(self.request(**{mesh.TUNNEL: lambda: True}), peer)
            self.assertNotIn("x-lab-sample-age", peer.headers)
            stream = (await app.events(self.request(path="/api/v1/events"))).body_iterator
            self.assertGreaterEqual(json.loads((await anext(stream))[6:])["sampleAge"], 8)
            await stream.aclose()
            self.assertNotIn("sampleAge", state)

    async def test_paired_interface_sampling_does_not_accelerate_tail_queries(self):
        room = Mock(links={"a": {}})
        waits = []
        addresses = {"192.168.1.20": "en0"}

        async def pause(seconds):
            if len(waits) == 20:
                raise asyncio.CancelledError
            waits.append(seconds)

        status = Mock(return_value=(addresses, {}, "Running", None, {}))
        with (patch.multiple(app, local={}, peers={}, tail_state=None, tail_destination=None, tail_until=0,
                             room=room, network=status),
              patch.object(app, "local_addresses", return_value=addresses),
              patch.object(asyncio, "sleep", pause), self.assertRaises(asyncio.CancelledError)):
            await app.watch_network()
        self.assertEqual(waits, [.5] * 20)
        self.assertEqual(status.call_count, 2)
        room.uplink_changed.assert_not_called()

    async def test_interface_probe_failure_revokes_remote_access_then_recovers(self):
        here = SimpleNamespace(ip="100.90.1.2")
        peers = {"100.90.3.4": "paired"}
        local = {here.ip: "tailscale0"}
        samples = [OSError("switching Wi-Fi"), (local, peers, "Running", here, {})]
        observed = []

        async def pause(seconds):
            observed.append((app.allowed("127.0.0.1", "127.0.0.1"),
                             app.allowed("100.90.3.4", here.ip)))
            if len(observed) == 2:
                raise asyncio.CancelledError

        with patch.multiple(app, local=local, peers=peers, tail_state="Running", tail_destination=here.ip,
                            tail_until=time.monotonic()+10, room=Mock(), network=Mock(side_effect=samples)), \
             patch.object(app.asyncio, "sleep", pause), self.assertRaises(asyncio.CancelledError):
            await app.watch_network()
        self.assertEqual(observed, [(True, False), (True, True)])

    def request(self, *, path="/api/v1/overview", query=b"", **scope):
        return Request(dict(type="http", method="GET", path=path, query_string=query,
                            client=("127.0.0.1", 4000), server=("127.0.0.1", 8080),
                            headers=[(b"host", b"127.0.0.1:8080"), (b"x-lab-delta", b"1"),
                                     (b"accept", mesh.FEED.encode())], **scope))

    async def test_delta_includes_corrected_queue_and_scope_resets_baseline(self):
        encoder = mesh.StatusEncoder(True)
        sample = dict(timestamp=1, viewScope="a", devices=[dict(id="a1", printQueue=dict(revision=1))])
        first = json.loads(encoder.encode(sample))
        sample["devices"][0]["printQueue"]["revision"] = 2
        sample["timestamp"] = 2
        delta = json.loads(encoder.encode(sample))
        self.assertEqual(mesh.merge_status(first["full"], delta, 1), sample)
        self.assertEqual(first["full"]["devices"][0]["printQueue"]["revision"], 1)
        sample.update(viewScope="b", timestamp=3, devices=[])
        self.assertEqual(json.loads(encoder.encode(sample))["full"], sample)
        for frame in range(3, 61):
            sample["timestamp"] += 1
            packet = json.loads(encoder.encode(sample))
            self.assertEqual("full" in packet, frame == 60)
        self.assertEqual(json.loads(mesh.StatusEncoder(False).encode(sample)), sample)

    async def test_compact_feed_requires_signed_caller_and_stops_after_pair_loss(self):
        state = dict(timestamp=1, devices=[])
        allowed = True
        with patch.multiple(app, sample=state, healthy=lambda: True, dashboard_sample=lambda _: state):
            self.assertEqual(await app.overview(self.request()), state)
            self.assertEqual(await app.overview(self.request(**{mesh.TUNNEL: lambda: True})), state)
            reply = await app.overview(self.request(**{mesh.CALLER: "a", mesh.TUNNEL: lambda: allowed}))
            self.assertEqual(reply.media_type, mesh.FEED)
            self.assertEqual(reply.headers["x-lab-delta"], "1")
            frame = await anext(reply.body_iterator)
            self.assertEqual(len(frame) - 4, int.from_bytes(frame[:4], "big"))
            self.assertEqual(json.loads(zlib.decompress(frame[4:])), dict(seq=0, full=state))
            allowed = False
            with patch.object(app.asyncio, "sleep"), self.assertRaises(StopAsyncIteration):
                await anext(reply.body_iterator)

    async def test_view_completion_is_independent_of_a_new_device_sample(self):
        data = dict(timestamp=1, devices=[], viewPending=["slow"])
        views = SimpleNamespace(completed=asyncio.Event(), pending_ids=lambda: [])
        room = SimpleNamespace(links={"host": {}}, views=views)
        with patch.multiple(app, room=room, sample=data, healthy=lambda: True, dashboard_sample=lambda _: data):
            result = await app.events(self.request(path="/api/v1/events", query=b"delta=1"))
            frames = result.body_iterator
            self.assertEqual(json.loads((await anext(frames))[6:]), dict(seq=0, full=data))
            views.completed.set()
            views.completed = asyncio.Event()
            self.assertEqual(await asyncio.wait_for(anext(frames), .8), b"event: views\ndata: []\n\n")
            await frames.aclose()

    async def test_only_hashed_web_assets_are_cacheable_and_streams_remain_raw(self):
        async def reply(scope, receive, send):
            await Response(b"abcd"*1500, headers={"Cache-Control": "no-store"})(scope, receive, send)
        transport = httpx.ASGITransport(app=serve.browser_transport(reply))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8080",
                                     headers={"accept-encoding": "gzip"}) as client:
            for path in ("/assets/index-Abcdef12.js", "/assets/site-12345_AB.css", "/assets/step-1234-ab_.wasm"):
                res = await client.get(path)
                self.assertEqual(res.headers.get("content-encoding"), "gzip")
                self.assertIn("immutable", res.headers["cache-control"])
            for path in ("/api/v1/overview", "/manage/compute/center", "/api/v1/files"):
                res = await client.get(path)
                self.assertEqual(res.headers.get("content-encoding"), "gzip")
                self.assertEqual(res.headers["cache-control"], "no-store")
            for path in ("/", "/api/v1/events?delta=1", "/api/v1/devices/a1/live", "/assets/test.js",
                         "/mcp", "/manage/mesh/peer/"+"a"*32+"/api/v1/print-history/1/archive/download"):
                res = await client.get(path)
                self.assertNotIn("content-encoding", res.headers)
                self.assertEqual(res.headers["cache-control"], "no-store")
            for path in ("/manage/dataset/edit", "/manage/bed/photo", "/manage/bed/capture"):
                self.assertNotIn("content-encoding", (await client.post(path)).headers)
            for path in ("/manage/dataset/list", "/manage/bed/list"):
                self.assertEqual((await client.post(path)).headers.get("content-encoding"), "gzip")
            self.assertNotIn("content-encoding", (await client.get("/api/v1/overview",
                             headers={"accept-encoding": "identity"})).headers)


class Tests(unittest.TestCase):
    def test_access(self):
        with patch.multiple(app, peers={"100.64.0.2":"phone"}, tail_destination="100.64.0.1",
                            tail_until=time.monotonic()+10, local={"100.64.0.1":"tailscale0"}):
            self.assertFalse(app.allowed("192.168.1.5", "192.168.1.2"))
            self.assertTrue(app.allowed("100.64.0.2", "100.64.0.1"))
            self.assertFalse(app.allowed("100.64.0.3", "100.64.0.1"))
            self.assertFalse(app.allowed("100.64.0.2", "192.168.1.2"))
            self.assertFalse(app.allowed("127.0.0.1", "192.168.1.2"))
            with patch.object(app,"tail_until",0):
                self.assertFalse(app.allowed("100.64.0.2", "100.64.0.1"))

    def test_remote_web_never_grants_mcp_or_forwarded_access(self):
        with patch.multiple(app, peers={"100.64.0.2":"phone"}, tail_destination="100.64.0.1",
                            tail_until=time.monotonic()+10,local={"100.64.0.1":"tailscale0"}), \
             TestClient(app.app,base_url="http://100.64.0.1:8080",client=("100.64.0.2",4040)) as c:
            self.assertTrue(c.get("/api/v1/access").json()["manage"])
            for method, path in [("POST","/mcp"),("DELETE","/mcp"),("POST","/mcp/uploads"),("GET","/mcp/route")]:
                self.assertEqual(c.request(method,path).status_code,403)
            self.assertEqual(c.get("/api/v1/access",headers={"host":"localhost:8080"}).status_code,403)
            app.peers.clear()
            self.assertEqual(c.get("/api/v1/overview").status_code,403)
        with TestClient(app.app,base_url="http://localhost:8080",client=("127.0.0.1",4000)) as c:
            for path in ("/mcp","/mcp/uploads","/mcp/route","/api/v1/access"):
                self.assertEqual(c.get(path,headers={"x-forwarded-for":"100.64.0.2"}).status_code,403)

    def test_missing_and_error(self):
        d = normalize(
            dict(
                gcode_state="FAILED",
                print_error=32,
                ams={"ams": [{"id": "0", "tray": [{"id": "1", "remain": -1}]}]},
            )
        )
        self.assertIsNone(d["materials"][0]["type"])
        self.assertIsNone(d["materials"][0]["remaining"])
        self.assertEqual(len(d["errors"]), 2)
        self.assertEqual(d["temperatures"], {})

    def test_chamber(self):
        data = {"device": {"ctc": {"info": {"temp": 32}}}}
        self.assertNotIn("chamber", normalize(data, "A1")["temperatures"])
        self.assertEqual(normalize(data, "X2D")["temperatures"]["chamber"], [32, None])

    def test_mqtt(self):
        p = Printer.__new__(Printer)
        p.client = Mock(serial="fake")
        p.info = dict(id="a")
        p.model = "A1"
        p.updated = 0
        p.lock = Lock()
        p.subscribed(p.client, None, 0, [], None)

        def report(**changes):
            p.receive(
                None, None, SimpleNamespace(payload=json.dumps({"print": changes}))
            )

        report(
            gcode_state="RUNNING",
            mc_percent=3,
            ams={"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA"}]}]},
        )
        report(mc_percent=4, ams={"tray_now": "0"})
        self.assertTrue(p.snapshot()["materials"][0]["active"])
        self.assertEqual(p.snapshot()["progress"], 4)
        p.updated = time.time() - 50
        self.assertFalse(p.snapshot()["online"])
        self.assertIsNone(p.snapshot()["progress"])
        p.disconnect()
        self.assertEqual(p.snapshot()["connection"], "offline")
        p.subscribed(p.client, None, 0, [], None)
        report(gcode_state="IDLE")
        self.assertTrue(p.snapshot()["online"])
        self.assertFalse(p.snapshot()["materials"])
        for call in p.client.publish.call_args_list:
            self.assertEqual(
                json.loads(call.args[1]),
                dict(pushing=dict(sequence_id="0", command="pushall")),
            )

    def test_api(self):
        with TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as c:
            for endpoint in ["overview", "devices", "devices/a1", "system"]:
                self.assertEqual(c.get("/api/v1/" + endpoint).status_code, 200)
            self.assertEqual(c.get("/api/v1/devices/absent").status_code, 404)
            self.assertEqual(
                c.get("/healthz", headers={"host": "invalid.example"}).status_code, 403
            )
            self.assertEqual(c.post("/api/v1/devices/a1").status_code, 405)
