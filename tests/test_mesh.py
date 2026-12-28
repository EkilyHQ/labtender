"""Two independent collectors, fake Tailscale IPs, no live printer or network access."""
import asyncio
import dataclasses
import json
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request
from starlette.responses import Response, StreamingResponse

import mesh
import windows_host
from admin import management, persist
from print_history import History
from test_new_jobs import sliced
from test_reprint import archive, fake_printer, populate

LOCAL = "http://127.0.0.1:8081"
HEADERS = {"origin": LOCAL, "x-labtender": "manage"}
A = mesh.Machine("alpha", "11", "100.64.0.1", "Desk")
B = mesh.Machine("beta", "23", "100.64.0.2", "Pi")


def choice(row, action="pair"):
    return {k: row[k] for k in ("id", "key", "node")} | {"action": action}


class Host:
    def __init__(self, folder, machine, node, *, with_identity=False):
        self.host = machine
        self.local = {"nodeId": node * 32}
        self.extra = {}
        self.room = mesh.Mesh(folder / "mesh.json", self.local, persist)
        self.dashboard = FastAPI()
        self.db = History(folder / "history.db")
        self.printer = fake_printer()
        populate(self.db, archive())
        self.admin = management({"devices": [], "lan": "192.0.2.0/24"}, [self.printer],
                                folder, 8081, history=self.db, room=self.room, identity=self.local if with_identity else None,
                                directory=lambda private: [dict(local=True, **self.local),
                                                           dict(local=False, nodeId="c" * 32)])
        self.base = "/manage/mesh/peer/" + self.local["nodeId"]

        @self.dashboard.get(mesh.OVERVIEW)
        async def overview(request: Request):
            assert mesh.TUNNEL in request.scope
            if getattr(self, "status_stream", False) and request.headers.get("accept") == mesh.FEED:
                async def frames():
                    encoder = mesh.StatusEncoder(True, relay=True)
                    while request.scope[mesh.TUNNEL]():
                        clock = dict(session=self.local["nodeId"][:16], number=time.monotonic_ns(), age=0.)
                        packet = dict(overview_data(request), timestamp=time.time(), sampleClock=clock)
                        chunk = zlib.compress(encoder.encode(packet), 1)
                        yield len(chunk).to_bytes(4, "big") + chunk
                        await asyncio.sleep(1)
                return StreamingResponse(frames(), media_type=mesh.FEED, headers={"x-lab-delta": "1"})
            return overview_data(request)

        def overview_data(request):
            return {"devices": [] if getattr(self, 'empty', False) else [dict(id="test", name="A1", online=True, errors=[], panels=[],
                                     printQueue=self.db.print_queues(["test"]).get("test"), **self.local, **self.extra)],
                    **({} if getattr(self, 'legacy', False) or request.scope.get('labtender.shortcut') else self.room.advertisement(request.scope)),
                    **({"capabilities": self.room.plugins.capabilities()} if self.room.plugins.drivers else {})}

        @self.dashboard.get("/api/v1/devices/test/live")
        async def live(request: Request):
            assert "cookie" not in request.headers
            assert "authorization" not in request.headers
            assert request.headers.get("accept") == "application/octet-stream"
            return Response(b"test-camera", media_type="application/octet-stream")

    async def inbound(self, scope, receive, send):
        return await self.room.incoming(scope, receive, send, self.dashboard, self.admin)

    def connect(self, other):
        self.room.transport = httpx.ASGITransport(app=other.inbound, client=(self.host.ip, 54321))
        self.room.update(self.host, {other.host.id: other.host})
        if not self.room.key:
            self.room.change(dict(action="enable"))

    def browser(self):
        return httpx.AsyncClient(base_url=LOCAL, headers=HEADERS, trust_env=False,
                                 transport=httpx.ASGITransport(app=self.admin, client=("127.0.0.1", 51000)))

    def raw(self, src=A.ip):
        return httpx.AsyncClient(base_url=f"http://{self.host.ip}:8080", trust_env=False,
                                 transport=httpx.ASGITransport(app=self.inbound, client=(src, 51000)))


class MeshTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.a, self.b = [
            Host(Path(self.enterContext(tempfile.TemporaryDirectory())), host, node)
            for host, node in [(A, "a"), (B, "b")]
        ]
        for host in (self.a, self.b):
            self.addCleanup(host.db.db.close)
        self.a.connect(self.b)
        self.b.connect(self.a)
        self.left, self.right = self.a.room, self.b.room

    async def pair(self):
        await self.left.probe(B)
        await self.right.probe(A)
        self.left.change(choice(self.left.status()["peers"][0]))
        self.assertFalse(await self.left.pull(B.id))
        await self.right.probe(A)
        entry = self.right.status()["peers"][0]
        self.assertTrue(entry["requesting"])
        self.right.change(choice(entry))
        self.assertTrue(await self.left.pull(B.id))
        self.assertTrue(await self.right.pull(A.id))

    async def test_delayed_network_scan_preserves_only_a_paired_signed_overview(self):
        await self.pair()
        left, right = self.left, self.right
        scope = left.views.scope()
        right.last -= mesh.MAX_AGE + 1
        self.assertFalse(await left.pull(B.id))
        self.assertFalse(left.connected(B.id))
        self.assertEqual(left.views.scope(), scope)
        async with self.b.raw(src="100.64.0.5") as client:
            response = await client.get(mesh.PREFIX + mesh.OVERVIEW + "?" + mesh.studio.QUERY,
                                        headers=left.sign(B.id, "GET", mesh.OVERVIEW, mesh.studio.QUERY))
            self.assertEqual(response.status_code, 403)
        right.update(B, {A.id: A})
        self.assertTrue(await left.pull(B.id))
        self.assertTrue(left.connected(B.id))
        self.assertEqual(left.views.scope(), scope)

    async def test_peer_denial_outlives_restart_and_inflight_status_until_new_verified_poll(self):
        await self.pair()
        left, right = self.left, self.right
        scope = left.views.scope()
        link = left.links[B.id]
        right.change(choice(right.status()["peers"][0], "remove"))
        with patch.object(left, "persist", wraps=persist) as save:
            self.assertFalse(await left.pull(B.id))
            self.assertFalse(await left.pull(B.id))
            self.assertEqual(save.call_count, 1)
        denied = left.views.scope()
        self.assertNotEqual(denied, scope)
        self.assertFalse(await left.accept_status(B.id, B, A, link, b'{"devices":[]}', None))
        self.assertFalse(left.connected(B.id) or left.can_snapshot(B.id))
        cold = mesh.Mesh(left.path, self.a.local, persist, left.transport)
        cold.update(A, {B.id: B})
        self.assertEqual(cold.views.scope(), denied)
        await right.probe(A)
        right.change(choice(right.status()["peers"][0]))
        with patch.object(cold, "verified_reply", return_value=False):
            self.assertFalse(await cold.pull(B.id))
        self.assertFalse(cold.snapshot_nodes() or cold.can_snapshot(B.id))
        self.assertTrue(await cold.pull(B.id))
        self.assertEqual(cold.views.scope(), scope)
        later = mesh.Mesh(left.path, self.a.local, persist, left.transport)
        self.assertTrue(later.can_snapshot(B.id))
        self.assertFalse(later.connected(B.id))

    async def test_failed_denial_write_blocks_immediately_and_retries_on_repeat(self):
        await self.pair()
        left = self.left
        self.right.change(dict(action="pause"))
        with patch.object(left, "persist", side_effect=OSError), self.assertLogs(level="WARNING"):
            self.assertFalse(await left.pull(B.id))
        self.assertFalse(left.can_snapshot(B.id))
        self.assertFalse(await left.pull(B.id))
        cold = mesh.Mesh(left.path, self.a.local, persist, left.transport)
        self.assertFalse(cold.can_snapshot(B.id))

    async def test_camera_stream_replay_and_disconnect(self):
        await self.pair()
        app = FastAPI()

        @app.middleware("http")
        async def dashboard(request, call_next):
            return await call_next(request)

        @app.get("/api/v1/devices/{device}/live")
        async def live(device: str):
            async def stream():
                try:
                    await asyncio.sleep(0.03)
                    for frame in frames:
                        yield frame
                        await asyncio.sleep(0.01)
                    await asyncio.Event().wait()
                finally:
                    released.set()
            return StreamingResponse(stream(), media_type=mime)

        for device, mime, frames in (
            ("a1", "multipart/x-mixed-replace; boundary=frame", [b"--frame\r\n1", b"--frame\r\n2"]),
            ("x2d", "video/mp4", [b"ftyp", b"moof", b"mdat"]),
        ):
            path = "/api/v1/devices/" + device + "/live"
            headers = self.left.sign(B.id, "GET", path)
            scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                     "method": "GET", "path": mesh.PREFIX + path, "query_string": b"",
                     "server": (B.ip, 8080), "client": (A.ip, 51000), "headers": httpx.Headers(dict(headers, host=f"{B.ip}:8080")).raw}
            events = asyncio.Queue()
            events.put_nowait({"type": "http.request", "body": b"", "more_body": False})
            released = asyncio.Event()
            received = []

            async def send(message):
                if message["type"] == "http.response.start":
                    self.assertEqual(message["status"], 200)
                    self.assertIn(b"x-lab-reply", dict(message["headers"]))
                elif message.get("body"):
                    received.append(message["body"])
                    if received == frames:
                        events.put_nowait({"type": "http.disconnect"})

            async with asyncio.timeout(3):
                await self.right.incoming(scope, events.get, send, app, self.b.admin)
                self.assertEqual(received, frames)
                await released.wait()

        async with self.b.raw() as client:
            res = await client.request("GET", mesh.PREFIX + mesh.OVERVIEW, content=b"x",
                                       headers=self.left.sign(B.id, "GET", mesh.OVERVIEW))
            self.assertEqual(res.status_code, 413)
            res = await client.get(mesh.PREFIX + mesh.OVERVIEW,
                                   headers=self.left.sign(B.id, "GET", mesh.OVERVIEW))
            self.assertEqual(res.status_code, 200)

    async def test_admin_topology_only_projects_direct_local_links_without_probing(self):
        await self.left.probe(B)
        self.assertTrue(self.left.found)
        self.assertEqual(self.left.topology()["peers"], [])
        await self.pair()
        self.left.search_until = 0
        self.left.wake.clear()
        self.left.snapshots[B.id][0].update(kind="3d", openFrame=True, host="192.0.2.87",
                                            code="LOCAL_ONLY", jobId="SECRET")
        async with self.a.browser() as client:
            result = await client.get("/manage/nodes")
            self.assertEqual(result.status_code, 200)
            local, other = result.json()
            self.assertNotIn("sharing", other)
            status = local["sharing"]
            self.assertTrue(status["ready"])
            self.assertTrue(status["enabled"])
            [peer] = status["peers"]
            self.assertEqual(set(peer), {"name", "node", "online", "changed", "requesting",
                                          "connected", "devices", "transport"})
            self.assertEqual(peer["node"], self.b.local["nodeId"])
            self.assertTrue(peer["connected"])
            self.assertEqual(peer["devices"], [
                dict(id="test", name="A1", kind="3d", openFrame=True, online=True)
            ])
            self.assertEqual(self.left.search_until, 0)
            self.assertFalse(self.left.wake.is_set())
            for value in (B.ip, "192.0.2.87", "LOCAL_ONLY", "SECRET", "printQueue",
                          self.left.links[B.id]["key"]):
                self.assertNotIn(value, result.text)
            # The map grants no new remote administration path.
            reply = await client.get(self.b.base + "/manage/nodes")
            self.assertIn(reply.status_code, {403, 404})

    async def test_topology_outage_and_identity_changes_cannot_reuse_live_status(self):
        await self.pair()
        self.left.update(A, {})
        [offline] = self.left.topology()["peers"]
        self.assertFalse(offline["connected"])
        self.assertFalse(offline["devices"][0]["online"])
        self.assertTrue(self.left.snapshots[B.id][0]["online"])
        self.left.update(A, {B.id: dataclasses.replace(B, owner="different")})
        [changed] = self.left.topology()["peers"]
        self.assertTrue(changed["changed"])
        self.assertNotIn("devices", changed)
        self.left.change(choice(self.left.status(False)["peers"][0], "remove"))
        self.assertEqual(self.left.topology()["peers"], [])

    async def test_paired_template_subscription_is_explicit_and_keeps_last_good_on_disconnect(self):
        await self.pair()
        for host in (self.a, self.b):
            host.printer.snapshot = lambda: {}
        path = "/manage/template-updates"
        async with self.a.browser() as here, self.b.browser() as there:

            async def update(client, action, **extra):
                v = (await client.get("/manage/devices")).json()["version"]
                return await client.post(path, json=dict(version=v, action=action, **extra))

            peer = self.b.local["nodeId"]
            self.assertEqual((await here.get(mesh.TEMPLATES)).status_code, 403)
            self.assertEqual(
                (await update(here, "subscribe", name="甲工坊", peer=peer)).status_code, 400
            )
            definition = dict(
                schemaVersion=2,
                name="传感器",
                category="环境",
                driver="http-json",
                interval=10,
                metrics=[dict(label="温度", path="temp", unit="°C")],
                discovery=dict(method="mdns", service="_http._tcp", namePrefix="Meter"),
            )
            version = (await there.get("/manage/devices")).json()["version"]
            result = await there.post(
                "/manage/templates/save", json=dict(version=version, definition=definition)
            )
            self.assertEqual(result.status_code, 200, result.text)
            published = await update(there, "publish", ids=[result.json()["id"]])
            self.assertEqual(published.status_code, 200, published.text)
            r = await update(here, "subscribe", name="甲工坊", peer=peer)
            self.assertEqual(r.status_code, 200, r.text)
            sid = r.json()["sources"][0]["id"]
            self.assertNotIn("key", r.json()["sources"][0])
            found = (await here.get("/manage/devices")).json()
            self.assertEqual(
                [t["definition"] for t in found["templates"] if t["source"]], [definition]
            )
            self.assertEqual((await update(there, "publish", ids=[])).status_code, 200)
            checked = await update(here, "check", id=sid)
            self.assertEqual(checked.json()["sources"][0]["count"], 0)
            await update(there, "publish", ids=[result.json()["id"]])
            self.assertEqual((await update(here, "check", id=sid)).json()["sources"][0]["count"], 1)
            self.right.change(choice(self.right.status()["peers"][0], "remove"))
            offline = (await update(here, "check", id=sid)).json()["sources"][0]
            self.assertTrue(offline["error"])
            self.assertEqual(offline["count"], 1)
            self.a.printer.client.publish.assert_not_called()
            self.b.printer.client.publish.assert_not_called()

    async def test_two_accounts_same_printer_id_and_persistent_queues(self):
        await self.pair()
        self.assertEqual(self.left.devices()[0]["id"], "@" + "b" * 32 + ":test")
        self.assertEqual(self.right.devices()[0]["name"], "A1 · Desk")
        async with self.a.browser() as ui:
            base = self.b.base
            self.assertEqual((await ui.get(base + "/manage/devices")).status_code, 404)
            self.assertEqual((await ui.get(base + "/api/v1/devices/test/live",
                                           headers={"cookie":"private", "authorization":"private"})).content,
                             b"test-camera")
            upload = await ui.post(base + mesh.UPLOAD + "?device=test", content=sliced(),
                                   headers={"content-type": "application/octet-stream",
                                            "x-labtender-filename": quote("测试.3mf")})
            self.assertEqual(upload.status_code, 200, upload.text)
            selection = dict(upload=upload.json()["upload"], device="test", plate=2)
            preview = await ui.post(base + "/manage/jobs/paths", json=selection)
            self.assertIn(b"G1 X1 E0.1", preview.content)
            self.assertEqual((await ui.get(base + "/manage/files/staged/" + "a" * 64 + "/download")).status_code, 404)
            self.assertEqual((await ui.post(base + "/manage/files/folders", json={})).status_code, 404)
            route = base + "/manage/reprint/queue"
            job = dict(upload=upload.json()["upload"], plate=2, device="test", revision=0)
            self.assertEqual((await ui.post(route, json=job, headers={"origin":"http://example.net"})).status_code, 403)
            queued = await ui.post(route, json=job)
            self.assertEqual(queued.status_code, 200, queued.text)
            self.assertEqual(queued.json()["revision"], 1)
            saved = await ui.get(base + "/manage/files/queue/test/1/download")
            self.assertEqual(saved.content, self.b.db.queued_upload("test", 1).buf.getvalue())
            self.assertIn("attachment", saved.headers["content-disposition"])
            self.assertEqual((await ui.post(route, json=job)).status_code, 409)
            self.assertFalse(self.a.db.print_queues(["test"]))
            self.assertEqual(self.b.db.print_queues(["test"])["test"], queued.json())
            self.assertEqual((await ui.post(base+"/manage/reprint/start", json={"confirmed":True})).status_code, 400)
            self.a.printer.client.publish.assert_not_called()
            self.b.printer.client.publish.assert_not_called()
            self.right.change(choice(self.right.status()["peers"][0], "remove"))
            denial = await ui.post(route, json={"device":"test", "entry":1, "revision":1})
            self.assertEqual(denial.status_code, 503)
            self.assertEqual(self.b.db.print_queues(["test"])["test"], queued.json())
            self.assertFalse(self.left.devices())
            self.assertFalse(self.right.devices())

    async def test_stale_replay_tamper_wrong_identity_and_no_transit(self):
        await self.pair()
        async with self.b.raw() as sender:
            sign = self.left.sign
            headers = sign(B.id, "GET", mesh.OVERVIEW)
            path = mesh.PREFIX + mesh.OVERVIEW
            for change in [{"origin":"http://invalid"}, {"host":"127.0.0.1:8080"},
                           {"x-lab-to": A.id}, {"x-lab-tag": "0"*64}]:
                self.assertEqual((await sender.get(path, headers=headers | change)).status_code, 403)
            self.assertEqual((await sender.get(path+"?test", headers=headers)).status_code,403)
            self.assertEqual((await sender.get(path, headers=headers)).status_code,200)
            self.assertEqual((await sender.get(path, headers=headers)).status_code,403)
            with patch("mesh.time.time", return_value=time.time()-200):
                old = sign(B.id, "GET", mesh.OVERVIEW)
            self.assertEqual((await sender.get(path,headers=old)).status_code,403)
            for forbidden in ("/manage/node","/manage/devices","/manage/mesh","/mcp",
                              "/manage/mesh/peer/"+"f"*32+mesh.OVERVIEW,
                              "/manage/bed/samples","/api/v1/devices/test/snapshot"):
                for method in ("GET","POST"):
                    res = await sender.request(method, mesh.PREFIX+forbidden, headers=sign(B.id,method,forbidden))
                    self.assertEqual(res.status_code, 403)
            action = "/manage/light"
            headers = sign(B.id,"POST",action,body=b'{"id":"test","on":false}')
            changed = await sender.post(mesh.PREFIX + action, content=b'{"id":"test","on":true}',headers=headers)
            self.assertEqual(changed.status_code, 403)
            self.b.printer.client.publish.assert_not_called()
        async with self.b.raw("192.168.1.23") as client:
            self.assertEqual((await client.get(path, headers=sign(B.id,"GET",mesh.OVERVIEW))).status_code, 403)
            self.assertEqual((await client.get(mesh.PREFIX+"/hello", headers=self.left.headers(B))).status_code, 403)

    async def test_offline_reconnect_restart_and_reinstall(self):
        await self.pair()
        left = mesh.Mesh(self.left.path,self.a.local,persist,self.left.transport)
        self.assertNotIn("secret",json.dumps(left.status()))
        left.update(A, {B.id:B})
        self.assertTrue(await left.pull(B.id))
        left.update(A, {})
        self.assertFalse(left.devices()[0]["meshOnline"])
        left.update(A, {B.id:B})
        self.assertFalse(left.connected(B.id))
        self.assertTrue(await left.pull(B.id))
        left.update(A, {B.id:dataclasses.replace(B,owner="wrong")})
        self.assertFalse(left.trusted(B.id))
        self.assertTrue(left.status()["peers"][0]["changed"])
        left.update(dataclasses.replace(A,owner="different"), {B.id:B})
        self.assertTrue(left.status()["mismatch"])
        left.update(A, {B.id:B})
        self.right.change(dict(action="disable"))
        self.right.change(dict(action="enable"))
        await left.probe(B)
        self.assertTrue(left.status()["peers"][0]["changed"])
        self.assertFalse(await left.pull(B.id))
        left.change({"action":"disable"})
        self.assertFalse(left.devices())
        self.assertFalse(json.loads(left.path.read_text()))

    async def test_pairing_binds_current_keys_and_machine(self):
        await self.left.probe(B)
        entry = choice(self.left.status()["peers"][0])
        for changed in ({"node":"b"*31+"a"},{"key":"f"*64},{"id":"other"}):
            with self.assertRaises(HTTPException):
                self.left.change(entry | changed)
        self.left.update(A, {})
        with self.assertRaises(HTTPException):
            self.left.change(entry)
        self.assertFalse(self.left.links)


class WindowsTests(unittest.TestCase):
    def test_local_bootstrap_does_not_depend_on_tailscale_or_expose_admin(self):
        with tempfile.TemporaryDirectory() as base:
            home = Path(base)
            config = windows_host.load(home,persist)
            self.assertTrue(config["local_only"])
            self.assertFalse(config["devices"])
            self.assertEqual(config, windows_host.load(home,persist))
            with patch("windows_host.networks",return_value=[("Wi-Fi",mesh.ipaddress.ip_network("192.168.2.0/24"),"192.168.2.34")]):
                self.assertEqual(windows_host.select_lan("192.168.2.58"), ("Wi-Fi", "192.168.2.0/24"))
                for bad in ("192.168.2.34", "100.64.0.1", "192.168.2.255","192.168.1.120"):
                    with self.assertRaises(HTTPException):
                        windows_host.select_lan(bad)

    def test_topology_ignores_other_interfaces_and_offline_peers(self):
        def data(m):
            return dict(ID=m.id, UserID=int(m.owner), TailscaleIPs=[m.ip], HostName=m.name, Online=True)
        status = dict(BackendState="Running", Self=data(A), Peer={"key":data(B)})
        self.assertEqual(mesh.topology(status,{A.ip}), (A, {B.id:B}))
        self.assertEqual(mesh.topology(status,{}), (None,{}))
        for change in (dict(Online=False),dict(TailscaleIPs=["127.0.0.1"]),dict(UserID=0)):
            self.assertEqual(mesh.topology(status | {"Peer":{"key":data(B)|change}}, {A.ip}), (A,{}))
        self.assertEqual(mesh.topology(status | {"Peer":{"k":data(B),"k2":data(B)}}, {A.ip}), (None,{}))
