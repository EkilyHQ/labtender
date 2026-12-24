"""Fault injection between temporary ASGI hosts. No discovery, devices or outside network."""
import asyncio
import hashlib
import io
import os
import ssl
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException, Request

import jobs
import file_folders
import mesh
import reprint
import shared_devices
import studio_report
import test_membership as club
import view_cache
from test_new_jobs import sliced


class WeakNetwork(unittest.IsolatedAsyncioTestCase):
    wire = club.Members.wire
    poll = club.Members.poll

    async def asyncSetUp(self):
        await club.Members.asyncSetUp(self)
        club.create(self.a)
        club.enroll(self.a, self.b)
        club.enroll(self.b, self.c)
        await self.poll("abc")
        self.addAsyncCleanup(self.a.views.close)

    async def asyncTearDown(self):
        for host in self.hosts.values():
            host.printer.client.publish.assert_not_called()

    def interrupt(self, error):
        original = self.a.transport
        sent = []

        async def send(request):
            sent.append((request.method, request.url.host))
            if request.url.host == self.hosts["c"].host.ip and not request.url.path.endswith(mesh.OVERVIEW):
                raise error
            return await original.handle_async_request(request)

        self.a.transport = httpx.MockTransport(send)
        return sent

    async def test_one_signed_status_request_delivers_multiple_updates_on_normal_mesh(self):
        with patch.dict(os.environ, LABTENDER_DEMO="1"):
            import app
        host = self.hosts["b"]
        host.dashboard = FastAPI()
        host.dashboard.add_api_route(mesh.OVERVIEW, app.overview)
        peer = self.a.visible["b"]
        self.assertFalse(peer.overlay)
        row = self.a.snapshots["b"][0]
        sample = dict(timestamp=time.time() - 3, devices=[dict(row, name="first", progress=50)])
        ticks = []

        def status(request):
            self.assertEqual(request.scope[mesh.CALLER], "a")
            self.assertEqual(request.headers["accept"], mesh.FEED)
            self.assertEqual(request.headers["x-lab-delta"], "1")
            self.assertTrue(request.scope[mesh.TUNNEL]())
            return sample

        async def advance(_):
            ticks.append(sample["timestamp"])
            sample["timestamp"] += 1
            sample["devices"][0]["name"] = "new"
            sample["devices"][0].pop("progress", None)

        with (patch.multiple(app, sample=sample, healthy=lambda: len(ticks) < 3,
                             dashboard_sample=status, asyncio=SimpleNamespace(sleep=advance)),
              patch.object(self.a, "accept_status", wraps=self.a.accept_status) as receive,
              patch.object(self.a, "verified_reply", wraps=self.a.verified_reply) as verify):
            async with self.a.client(peer, 3) as client:
                await self.a.pull("b", poll_client=client, schedule=lambda *_: None)
        verify.assert_called_once()
        self.assertEqual(receive.await_count, 3)
        self.assertEqual(self.a.quality["b"]["stamp"], ticks[-1])
        self.assertEqual(self.a.snapshots["b"][0]["name"], "new")
        self.assertNotIn("progress", self.a.snapshots["b"][0])

    async def test_inflight_poll_is_retired_only_on_its_own_route_change(self):
        original = dict(self.a.tail_peers)
        started = {k: asyncio.Event() for k in ("b", "c")}
        retired = {k: asyncio.Event() for k in ("b", "c")}
        block = asyncio.Event()

        async def monitor(pk, _):
            started[pk].set()
            try:
                await block.wait()
            finally:
                retired[pk].set()

        with (patch.object(self.a, "direct", None),
              patch.object(self.a.chat.bridge, "run", block.wait),
              patch.object(self.a, "discover_shortcuts", lambda *_: None),
              patch.object(self.a, "monitor", monitor)):
            self.a.search_until = 0
            worker = asyncio.create_task(self.a.run())
            try:
                async with asyncio.timeout(3):
                    await asyncio.gather(*(event.wait() for event in started.values()))
                    started["b"].clear()
                    self.a.update(self.a.tail, {"c": original["c"]})
                    await retired["b"].wait()
                    self.assertFalse(retired["c"].is_set())
                    self.a.update(self.a.tail, original)
                    await started["b"].wait()
                    self.assertFalse(retired["c"].is_set())
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            self.assertTrue(retired["c"].is_set())

    async def test_transport_loss_uses_one_verified_read_then_returns_to_direct(self):
        sent = self.interrupt(httpx.ReadTimeout("link cut"))
        async with self.hosts["a"].browser() as browser:
            result = await browser.get(self.hosts["c"].base + "/api/v1/devices/test/live")
        self.assertEqual(result.content, b"test-camera")
        self.assertEqual(sent, [("GET", self.hosts[n].host.ip) for n in "cb"])
        self.assertFalse(self.a.connected("c"))
        self.assertEqual(self.a.replica_target("c").nodes, tuple(n*32 for n in "abc"))
        self.assertTrue(await self.a.pull("c"))
        self.assertEqual(self.a.replica_target("c"), "c")
        self.assertEqual(sum(d["meshNode"] == "c"*32 for d in self.a.devices(True)), 1)

    async def test_no_second_path_for_failed_auth_or_uncertain_write(self):
        err = httpx.ConnectError("TLS verification failed")
        err.__cause__ = OSError("transport error")
        err.__cause__.__cause__ = ssl.SSLCertVerificationError()
        sent = self.interrupt(err)
        async with self.hosts["a"].browser() as browser:
            result = await browser.get(self.hosts["c"].base + "/api/v1/devices/test/live")
            self.assertEqual(result.status_code, 502)
        self.assertEqual(len(sent), 1)
        self.assertTrue(self.a.connected("c"))
        self.wire("a")
        sent = self.interrupt(httpx.ReadTimeout("lost acknowledgement"))
        async with self.hosts["a"].browser() as browser:
            result = await browser.post(self.hosts["c"].base + "/manage/light",
                                        json={"device": "test", "on": True})
            self.assertEqual(result.status_code, 502)
        self.assertEqual([ip for verb, ip in sent if verb == "POST"], [self.hosts["c"].host.ip])
        self.assertTrue(self.a.connected("c"))

    async def test_timeout_of_all_paths_does_not_promote_a_stale_relay(self):
        host = self.a
        for k in "bc":
            host.quality[k] = dict(stamp=time.time(), seen=time.monotonic(), delay=0, gaps=0)
        stamps = {k:q["stamp"] for k,q in host.quality.items()}
        async def interrupted(request):
            raise httpx.ReadTimeout("no update", request=request)
        with patch.object(host, "transport", httpx.MockTransport(interrupted)):
            await asyncio.gather(*(host.pull(k) for k in "bc"))
        self.assertFalse(any(m.online for m in host.members().values()))
        self.assertTrue(all(host.quality[k]["interrupted"] for k in "bc"))
        self.assertEqual({k:q["stamp"] for k,q in host.quality.items()}, stamps)
        await self.poll("abc")
        self.assertTrue(all(host.connected(k) for k in "bc"))
        self.assertFalse(any(q.get("interrupted") for q in host.quality.values()))

    async def test_older_socket_failure_cannot_demote_newer_sample(self):
        room = self.a
        seen = room.reachable["c"]
        room.reachable["c"] = seen + .1
        self.assertIsNone(await room.read_failover("c", room.links["c"], room.visible["c"],
                                                   room.here, seen, httpx.ReadTimeout("late")))
        self.assertEqual(room.replica_target("c"), "c")

    async def test_write_preflight_does_not_wait_for_catalog_or_chat(self):
        with patch.object(self.a, "sync_metadata", new_callable=AsyncMock) as metadata, \
             patch.object(self.a.chat, "sync", new_callable=AsyncMock) as chat:
            self.assertTrue(await self.a.pull("b", preflight=True))
            metadata.assert_not_called()
            chat.assert_not_called()
            tasks = {}
            def schedule(key, callback, *args):
                tasks[key] = callback
            self.assertTrue(await self.a.pull("b", schedule=schedule))
            self.assertEqual(set(tasks), {("metadata", "b"), ("chat", "b")})
            metadata.assert_not_called()
            chat.assert_not_called()

    async def test_small_clock_lead_is_projected_only_on_the_live_dashboard(self):
        room = self.a
        peer = room.links["b"]
        received = time.time() + 1
        at = received + .013
        row = room.snapshots["b"][0] | dict(online=True, state="IDLE", updated=at, studioRevision=1,
                                             jobId=4, canReprint=True)
        args = ("b", room.visible["b"], room.here, peer)
        payload = mesh.encode_status(dict(timestamp=received + .040, devices=[row]))

        def view(dashboard=True):
            return next(r for r in room.devices(dashboard=dashboard) if r["meshNode"] == peer["node"])

        with patch.object(mesh.time, "time", return_value=received):
            self.assertTrue(await room.accept_status(*args, payload, None, preflight=True))
            live = view()
            self.assertAlmostEqual(live["updated"], received - .027, places=5)
            self.assertFalse(live["canReprint"])
            self.assertIsNone(live["jobId"])
            self.assertEqual(view(False)["updated"], at)
            self.assertFalse(view(False)["canReprint"])
            self.assertIsNone(view(False)["jobId"])
            self.assertEqual(room.snapshots["b"][0], row)
            first = room.quality["b"].copy()
        with patch.object(mesh.time, "time", return_value=received + .002):
            self.assertTrue(await room.accept_status(*args, payload, None, preflight=True))
            self.assertEqual(first, room.quality["b"])
            self.assertEqual(live["updated"], view()["updated"])
        with patch.object(mesh.time, "time", return_value=received + .1):
            self.assertEqual(view()["updated"], at)

    async def test_membership_does_not_extend_a_stale_sample_for_mcp_or_a_legacy_view(self):
        room = self.a
        row = room.snapshots["b"][0]
        row.update(state="RUNNING", online=True, canReprint=True, jobId=4)
        for age, interrupted in ((10, False), (.01, True)):
            room.quality["b"] = dict(stamp=time.time(), seen=time.monotonic()-age, delay=0, gaps=0,
                                     interrupted=interrupted)
            self.assertTrue(room.connected("b"))
            for dashboard in (False, True):
                copy = next(d for d in room.devices(dashboard=dashboard)
                            if d["meshNode"] == room.links["b"]["node"])
                self.assertFalse(copy["online"] or copy["canReprint"] or copy["jobId"])
                self.assertEqual((copy["state"], copy["lastState"]), ("OFFLINE", "RUNNING"))
            self.assertTrue(row["online"] and row["canReprint"])

    async def test_order_across_clock_rollback_needs_new_sample_from_same_session(self):
        room = self.a
        args = ("b", room.visible["b"], room.here, room.links["b"])
        original = room.snapshots["b"][0]
        first = time.time() + 1
        async def read(stamp, number, session="a"*16, age=.02):
            payload = mesh.encode_status(dict(timestamp=stamp, devices=[dict(original, progress=number)],
                sampleClock=dict(session=session, number=number, age=age)))
            with patch.object(mesh.time, "time", return_value=stamp):
                return await room.accept_status(*args, payload, None, preflight=True)
        self.assertTrue(await read(first, 41))
        self.assertFalse(await read(first-35, 42, "b"*16))
        self.assertFalse(await read(first-35, 42, age=12))
        self.assertTrue(await read(first-35, 42))
        self.assertFalse(await read(first, 41))
        self.assertFalse(await read(first, 42))
        seen = room.reachable["b"]
        self.assertTrue(await read(first-35, 42))
        self.assertEqual(room.reachable["b"], seen)
        room.reachable.clear()
        self.assertFalse(await read(first-35, 42))
        self.assertFalse(room.connected("b"))
        self.assertTrue(await read(first-35, 43))
        self.assertEqual(room.snapshots["b"][0]["progress"], 43)

    async def test_duplicate_status_does_not_renew_liveness_or_undo_newer_data(self):
        room = self.a
        link = room.links["b"]
        row = room.snapshots["b"][0]
        stamp = time.time()
        args = ("b", room.visible["b"], room.here, link)
        async def update(at, name):
            payload = mesh.encode_status(dict(timestamp=at, devices=[dict(row, name=name)]))
            return await room.accept_status(*args, payload, None, preflight=True)
        self.assertTrue(await update(stamp, "current"))
        seen = room.reachable["b"]
        with patch.object(room.workspace, "receive", wraps=room.workspace.receive) as receive:
            self.assertTrue(await update(stamp, "duplicate"))
            receive.assert_called_once()
        self.assertFalse(await update(stamp-1, "late"))
        self.assertEqual(room.snapshots["b"][0]["name"], "current")
        self.assertEqual(room.reachable["b"], seen)
        with patch.object(mesh.time, "time", return_value=stamp + 14):
            self.assertFalse(await update(stamp, "frozen"))
        self.assertEqual(room.reachable["b"], seen)
        with patch.object(room.workspace, "receive", side_effect=lambda *_: room.links.pop("b")):
            self.assertFalse(await update(stamp, "revoked"))

    async def test_live_offers_do_not_starve_the_second_owner_or_keep_replaced_links(self):
        library = self.a.files
        self.addAsyncCleanup(library.close)
        b, c = self.a.links["b"], self.a.links["c"]
        calls = []

        async def fill(pk, link, offers):
            calls.append((pk, offers))
            if len(calls) == 1:
                library.offer("c", c, ["superseded"])
                library.offer("b", b, ["later"])
                library.offer("c", c, ["current"])
                library.offer("removed", {}, ["stale"])
                await asyncio.sleep(0)
                self.assertEqual(len(calls), 1)

        with patch.object(library, "fill_folders", fill):
            library.offer("b", b, ["first"])
            await library.filling
        self.assertEqual(calls, [("b", ["first"]), ("c", ["current"]), ("b", ["later"])])
        self.assertFalse(library.offers)

    async def test_organized_original_fills_over_relay_and_respects_revocation(self):
        raw = sliced(extra={"Metadata/extra.txt": b"filed"})
        key = hashlib.sha256(raw).hexdigest()
        owner = self.hosts["c"]
        for h in (owner, self.hosts["a"]):
            with h.db.connection() as db:
                db.execute("INSERT INTO file_folders VALUES(3,0,'Filed')")
                db.execute("INSERT INTO file_placements VALUES(?,3)",(key,))
        owner.db.save_project(raw, dict(sha256=key, filename="part.gcode.3mf", project=False,
                                        plates=[1,2], model="A1"),3)
        @owner.dashboard.get("/api/v1/files")
        async def files(req: Request):
            return await view_cache.respond(req, dict(nodeId=owner.local["nodeId"], items=[],
                                                       filedSlices=file_folders.filed_slices(owner.db)))
        lib = self.a.files
        self.addAsyncCleanup(lib.close)
        # A read must follow the live, authenticated member route. The
        # existing full recovery protocol stays restricted to adjacent peers.
        self.interrupt(httpx.ConnectError("path lost"))
        link = self.a.links["c"]
        await lib.catalog("c",link,"sync")
        self.assertIsNotNone(lib.filling)
        await lib.filling
        self.assertFalse(self.a.connected("c"))
        self.assertIsNone(self.hosts["a"].db.original(key))
        self.assertEqual((await lib.asset(key,2,"download")).body,raw)
        self.assertEqual(file_folders.filed_slices(self.hosts["a"].db),[])
        path = "/manage/files/filed/"+key+"/download"
        async with owner.browser() as browser:
            self.assertEqual((await browser.get(path)).status_code,403)
        with owner.db.connection() as db:
            db.execute("INSERT INTO hidden_folders VALUES(3,?)",(int(time.time()),))
        self.assertFalse(file_folders.filed_slices(owner.db))
        with self.assertRaises(HTTPException):
            await self.a.file_request("c",path,len(raw))
        self.wire("a","")
        self.assertEqual((await lib.asset(key,2,"download")).body,raw)
        with patch.object(self.a,"can_snapshot",return_value=False):
            self.assertIsNone(lib.cache.get(key,2,"download"))
            self.assertFalse(lib.cache.index()[1])
            with self.assertRaises(HTTPException):
                await lib.asset(key,2,"download")

    async def test_relay_services_live_library_and_reports_then_demotes_to_snapshot(self):
        raw = sliced()
        key = hashlib.sha256(raw).hexdigest()
        owner = self.hosts["c"]
        entry = dict(sha256=key, size=len(raw), uses=[dict(kind="archive", record=1, plate=1,
                     device="test", printer="A1", filename="sample.gcode.3mf", task="part", at=12)])

        def install(host):
            @host.dashboard.get("/api/v1/files")
            async def files(req: Request):
                return await view_cache.respond(req, dict(nodeId=host.local["nodeId"],
                                                          items=[entry] if host is owner else []))

            @host.dashboard.get(mesh.REPORT)
            async def report(req: Request):
                return await view_cache.respond(req, studio_report.local(host.db, {}))

        for name in "bc":
            install(self.hosts[name])

        @owner.dashboard.get("/api/v1/print-history/1/archive")
        async def info():
            return owner.db.preview_info(jobs.Archive(io.BytesIO(raw), "sample.gcode.3mf", 1))

        @owner.dashboard.get("/api/v1/print-history/1/archive/download")
        async def download():
            return reprint.download(raw, "sample.gcode.3mf")

        self.interrupt(httpx.ConnectError("direct path gone"))
        sync = {}
        lib = self.a.files
        rows, _, partial = await lib.merged([], mode="settle", sync=sync)
        self.assertFalse(partial, sync)
        self.assertEqual(sync["snapshots"], 0)
        self.assertFalse(rows[0].get("snapshotOnly"))
        self.assertEqual(lib.sources[key][0].pk, "c")
        self.assertEqual((await lib.asset(key, 1, "download")).body, raw)
        _, report = await studio_report.sources_for(self.hosts["a"].db, {}, self.a, mode="settle")
        self.assertEqual((report["hosts"], report["offline"]), (3, 0))
        self.wire("a", "")
        rows, _, partial = await lib.merged([], mode="first", sync=sync)
        self.assertTrue(partial)
        self.assertEqual(sync["snapshots"], 2)
        self.assertNotIn(key, lib.sources)
        self.assertTrue(rows[0]["cachedOriginal"])
        self.assertEqual((await lib.asset(key, 1, "download")).body, raw)

    async def test_slow_peer_cannot_occupy_all_slots_or_block_foreground_reads(self):
        blocked, release = asyncio.Event(), asyncio.Event()
        cache = self.a.views
        calls = 0

        async def slow(_):
            nonlocal calls
            calls += 1
            blocked.set()
            await release.wait()
            return b"late"

        names = ("files", "materials", "timeline", "report")
        jobs = [asyncio.create_task(cache.read("b", key, slow, 60, "sync")) for key in names]
        try:
            async with asyncio.timeout(2):
                await blocked.wait()
                self.assertFalse(cache.pending_ids())
                fast = AsyncMock(return_value=b"early")
                value = await cache.read("c", "files", fast, 60, "settle")
                self.assertEqual(value.record.data, b"early")
                self.assertEqual(calls, 1)
                waiting = await cache.read("b", "report", slow, 60, "first")
                self.assertEqual(cache.pending_ids(), [waiting.pending])
                self.assertEqual(waiting.headers()["X-Lab-Pending"], waiting.pending)
                partial = await cache.read("b", "report", slow, 60, "progress")
                self.assertTrue(partial.refreshing)
                self.assertEqual(partial.pending, waiting.pending)
                self.assertEqual(calls, 2)
        finally:
            release.set()
            await asyncio.gather(*jobs)
        self.assertFalse(cache.pending_ids())
        self.assertEqual(calls, 4)
        value = await cache.read("b", "report", slow, 60, "progress")
        self.assertFalse(value.stale or value.refreshing)
        self.assertEqual(value.record.data, b"late")
        self.assertEqual(calls, 4)

    async def test_denial_survives_reconnect_and_progress_does_not_retry(self):
        cache = self.a.views
        cache.save("b", "files", view_cache.Record(b"private", time.time(), True))
        reject = AsyncMock(side_effect=HTTPException(403))
        await cache.read("b", "files", reject, 0, "refresh")
        self.assertTrue((await cache.read("b", "files", reject, 0, "settle")).denied)
        cache.disconnect("b")
        result = await cache.read("b", "files", reject, 0, "progress")
        self.assertTrue(result.denied)
        self.assertIsNone(result.record)
        self.assertEqual(reject.await_count, 1)


class PhysicalDevice(unittest.TestCase):
    def test_only_the_overview_moves_to_the_available_connection(self):
        key = "a"*64
        here = dict(id="local", kind="3d", online=False, printQueue={"items": [1, 2]})
        peer = dict(id="@other:test", kind="3d", physical=key, meshNode="other", meshOnline=True,
                    meshHost="Pi", online=True, printQueue={"items": [3]})
        first, second = shared_devices.aggregate([here], [peer], {"local": key}, "Mac")
        self.assertEqual(first["alternateOf"], second["id"])
        self.assertNotIn("alternateOf", second)
        self.assertEqual([c["waiting"] for c in second["connections"]], [1, 2])
        self.assertEqual((first["printQueue"], second["printQueue"]), (here["printQueue"], peer["printQueue"]))
        here["online"] = True
        first, second = shared_devices.aggregate([here], [peer], {"local": key}, "Mac")
        self.assertEqual(second["alternateOf"], first["id"])
