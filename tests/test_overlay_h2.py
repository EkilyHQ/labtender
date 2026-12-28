"""Real TLS negotiation and independent, bounded overlay control calls."""
import asyncio
import hashlib
import ssl
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

import anyio
from anyio.streams.tls import TLSStream
import httpcore
import httpx
from starlette.responses import Response
import uvicorn

import lan_mesh
import mesh_h2
import mesh_http
import studio_mesh
import studio_store


class ControlStreams(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.held = 0
        ctx, leaf = lan_mesh.credentials()
        self.ctx = ctx
        ctx.set_alpn_protocols(["h2", "http/1.1"])
        config = uvicorn.Config(self.incoming, interface="asgi3", ws="none", proxy_headers=False,
                                log_config=None, access_log=False, lifespan="off", limit_concurrency=48)
        config.load()
        self.state = uvicorn.Server(config).server_state
        self.listener = mesh_h2.Listener(self.incoming, config, self.state)
        loop = asyncio.get_running_loop()
        self.server = await loop.create_server(self.listener.protocol, "127.0.0.1", 0, ssl=ctx, ssl_shutdown_timeout=1)
        self.url = "https://127.0.0.1:%d/mesh/v1" % self.server.sockets[0].getsockname()[1]
        self.route = lan_mesh.Route(None, "127.0.0.1", "n", "k", hashlib.sha256(leaf).hexdigest(),
                                    lan_mesh.pinned(leaf), lan_mesh.pinned(leaf))
        self.pool = mesh_http.control_pool(self.route)

    async def asyncTearDown(self):
        self.release.set()
        await self.pool.retire()
        self.server.close()
        self.listener.stop()
        await self.listener.drain()
        await self.server.wait_closed()
        self.assertFalse(self.listener.active or self.state.tasks or self.state.connections)

    async def incoming(self, scope, receive, send):
        headers = dict(scope["headers"])
        self.requests.append((scope["http_version"], scope["client"], headers))
        while (await receive()).get("more_body"):
            pass
        if b"x-hold" in headers:
            self.held += 1
            self.started.set()
            await self.release.wait()
        await Response(b"ok", headers={"set-cookie": "old=never"})(scope, receive, send)

    async def request(self, lane=mesh_http.INTERACTIVE, **headers):
        async with self.pool.borrow(3, lambda: True, lane) as session:
            return await session.post(self.url + studio_store.RPC, content=b"payload", headers=headers)

    async def test_six_stalled_reads_leave_a_warm_foreground_stream_without_shared_headers(self):
        self.assertIsNot(self.route.context, self.route.control)
        self.assertEqual((await self.request(mesh_http.WARM)).http_version, "HTTP/2")
        tasks = [asyncio.create_task(self.request(lane, **{"x-hold": "yes"})) for lane in
                 (mesh_http.WARM, mesh_http.SURVEY, mesh_http.SURVEY, mesh_http.MAINTENANCE,
                  mesh_http.RECOVERY, mesh_http.RECOVERY)]
        try:
            async with asyncio.timeout(2):
                while self.held < len(tasks):
                    await asyncio.sleep(.01)
                result = await self.request(**{"x-new": "yes"})
            self.assertEqual(result.content, b"ok")
            self.assertEqual(self.pool.active, len(tasks))
            self.assertEqual(len({item[1] for item in self.requests}), len(tasks))
            self.assertEqual(self.requests[-1][:2], self.requests[0][:2])
            self.assertEqual(self.requests[-1][2].get(b"x-new"), b"yes")
            self.assertNotIn(b"x-hold", self.requests[-1][2])
            self.assertTrue(all(b"cookie" not in headers
                                for version, _, headers in self.requests))
        finally:
            self.release.set()
            await asyncio.gather(*tasks)
        self.assertEqual(self.pool.http2, 3)
        self.assertEqual(sum(x["independent"] for x in self.pool.report().values()), 5)
        self.assertEqual(self.pool.report()[mesh_http.INTERACTIVE]["http2"], 1)
        self.assertFalse(self.pool.report()[mesh_http.INTERACTIVE]["independent"] or self.pool.opening)

    async def test_first_survey_can_use_proved_socket_before_preheat_reply_returns(self):
        async def preheat():
            async with self.pool.borrow(3, lambda: True, mesh_http.WARM, bootstrap=True) as session:
                await session.get(self.url + "/hello", headers={"x-hold": "yes"})

        task = asyncio.create_task(preheat())
        try:
            await asyncio.wait_for(self.started.wait(), 1)
            for lane in (mesh_http.INTERACTIVE, mesh_http.SURVEY):
                result = await asyncio.wait_for(self.request(lane), 1)
                self.assertEqual((result.http_version, result.content), ("HTTP/2", b"ok"))
                self.assertFalse(task.done())
                self.assertEqual(self.requests[0][1], self.requests[-1][1])
            self.assertEqual(len(self.requests), 3)
        finally:
            self.release.set()
            await task
        self.assertFalse(self.pool.primary or self.pool.bootstrap or self.pool.opening)

    async def test_recovered_survey_keeps_its_socket_after_a_shared_bootstrap_fails(self):
        # The first request loses its dial after a sibling has selected the
        # same pool. A successful reconnect must belong to the pool and be
        # reused. No third dial and no orphaned second connection.
        original = httpcore.AnyIOBackend.connect_tcp
        started, release = asyncio.Event(), asyncio.Event()
        attempts = []

        async def fail_first(backend, *args, **kw):
            attempts.append(1)
            if len(attempts) == 1:
                started.set()
                await release.wait()
                raise httpcore.ConnectError("network changed")
            return await original(backend, *args, **kw)

        async def warm():
            async with self.pool.borrow(3, lambda: True, mesh_http.WARM, bootstrap=True) as session:
                await session.get(self.url + "/hello")

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", fail_first):
            boot = asyncio.create_task(warm())
            await asyncio.wait_for(started.wait(), 1)
            survey = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-seq": "one"}))
            try:
                async with asyncio.timeout(2):
                    while self.pool.primary != 2:
                        await asyncio.sleep(0)
                self.assertFalse(survey.done())
                release.set()
                with self.assertRaises(httpx.ConnectError):
                    await boot
                self.assertEqual((await survey).http_version, "HTTP/2")
                self.assertEqual((await self.request(**{"x-seq": "two"})).content, b"ok")
            finally:
                release.set()
                await asyncio.gather(boot, survey, return_exceptions=True)
        self.assertEqual([h[b"x-seq"] for _, _, h in self.requests], [b"one", b"two"])
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.requests[0][1], self.requests[1][1])
        self.assertFalse(self.pool.active or self.pool.opening)

    async def test_eof_during_h2_send_is_a_transport_loss_and_never_replays_a_body(self):
        await self.request(mesh_http.WARM)
        with patch.object(TLSStream, "send", side_effect=anyio.EndOfStream):
            with self.assertRaises(httpx.NetworkError):
                await self.request(**{"x-once": "a"})
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.pool.active or self.pool.opening)
        self.assertEqual((await self.request(**{"x-once": "b"})).content, b"ok")
        self.assertEqual([h.get(b"x-once") for _, _, h in self.requests], [None, b"b"])

    async def test_cancelled_waiter_then_changed_pairing_behind_bootstrap_never_sends(self):
        original = httpcore.AnyIOBackend.connect_tcp
        started, release = asyncio.Event(), asyncio.Event()
        valid = True

        async def held(backend, *args, **kw):
            started.set()
            await release.wait()
            return await original(backend, *args, **kw)

        async def send(bootstrap):
            lane = mesh_http.WARM if bootstrap else mesh_http.SURVEY
            async with self.pool.borrow(3, lambda: bootstrap or valid, lane, bootstrap=bootstrap) as client:
                return await client.get(self.url + "/hello", headers={"x-boot": str(int(bootstrap))})

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", held):
            boot = asyncio.create_task(send(True))
            await asyncio.wait_for(started.wait(), 1)
            first = asyncio.create_task(send(False))
            try:
                async with asyncio.timeout(2):
                    while self.pool.primary != 2:
                        await asyncio.sleep(0)
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                second = asyncio.create_task(send(False))
                try:
                    async with asyncio.timeout(2):
                        while self.pool.primary != 2:
                            await asyncio.sleep(0)
                    valid = False
                    release.set()
                    with self.assertRaises(httpx.RequestError):
                        await second
                    self.assertEqual((await boot).content, b"ok")
                finally:
                    release.set()
                    await asyncio.gather(second, return_exceptions=True)
            finally:
                release.set()
                await asyncio.gather(boot, first, return_exceptions=True)
        self.assertEqual([h[b"x-boot"] for _, _, h in self.requests], [b"1"])
        self.assertFalse(self.pool.active or self.pool.opening)

    async def test_unfinished_first_dial_does_not_multiply_short_recovery_attempts(self):
        open_tcp = httpcore.AnyIOBackend.connect_tcp
        started = asyncio.Event()
        attempts = []

        async def stalled(backend, *args, **kw):
            attempts.append(1)
            if not started.is_set():
                started.set()
                await self.release.wait()
            return await open_tcp(backend, *args, **kw)

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", stalled):
            warm = asyncio.create_task(self.request(mesh_http.WARM))
            await asyncio.wait_for(started.wait(), 1)
            reads = [asyncio.create_task(self.request(mesh_http.RECOVERY, **{"x-fresh": str(i)}))
                     for i in range(2)]
            try:
                async with asyncio.timeout(2):
                    while self.pool.report()[mesh_http.RECOVERY]["reuseWaits"] < 2:
                        await asyncio.sleep(.01)
                self.assertEqual(len(attempts), 1)
                self.assertFalse(self.requests)
                reads[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await reads[0]
                self.assertEqual((await asyncio.wait_for(self.request(), 1)).content, b"ok")
                self.assertEqual((await asyncio.wait_for(reads[1], 1)).content, b"ok")
                self.assertFalse(warm.done())
                self.assertEqual(len(attempts), 2)
                self.assertEqual([r[2].get(b"x-fresh") for r in self.requests], [None, b"1"])
            finally:
                self.release.set()
                await asyncio.gather(warm, *reads, return_exceptions=True)
        self.assertFalse(self.pool.opening or self.pool.active)

    async def test_stalled_negotiation_cannot_claim_foreground_slot_or_duplicate_a_vote(self):
        open_tcp = httpcore.AnyIOBackend.connect_tcp
        held = asyncio.Event()

        async def stall(backend, *args, **kw):
            if not held.is_set():
                held.set()
                await self.release.wait()
            return await open_tcp(backend, *args, **kw)

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", stall):
            warm = asyncio.create_task(self.request(mesh_http.WARM))
            try:
                await asyncio.wait_for(held.wait(), 1)
                response = await asyncio.wait_for(self.request(**{"x-new": "yes"}), 1)
                self.assertEqual(response.http_version, "HTTP/1.1")
                self.assertFalse(warm.done())
                self.assertEqual(self.pool.report()[mesh_http.INTERACTIVE]["independent"], 1)
            finally:
                self.release.set()
                await warm
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.pool.http2, 1)
        self.assertEqual(sum(b"x-new" in r[2] for r in self.requests), 1)
        self.assertFalse(self.pool.opening)

    async def test_old_http1_peer_without_alpn_preserves_fresh_requests(self):
        self.ctx.set_alpn_protocols([])
        for lane in (mesh_http.WARM, mesh_http.SURVEY, mesh_http.INTERACTIVE):
            self.assertEqual((await self.request(lane)).http_version, "HTTP/1.1")
        self.assertEqual(len({item[1] for item in self.requests}), 1)
        self.assertFalse(self.pool.http2)
        self.assertTrue(all(b"cookie" not in r[2] for r in self.requests))

    async def warm_slow_path(self):
        # Use a real ALPN handshake and vary the classification threshold
        # instead of depending on the scheduling speed of this host.
        with patch.object(mesh_http, "SLOW_DIAL", 0):
            self.assertEqual((await self.request(mesh_http.WARM)).http_version, "HTTP/2")
        self.assertTrue(self.pool.costly())

    async def test_two_stalled_surveys_can_share_two_slow_connections_with_two_new_foreground_reads(self):
        await self.warm_slow_path()
        # No third TCP connection is allowed. Both background requests must
        # stay blocked until the two foreground replies have been consumed.
        async def warm(_cold):
            await self.request(mesh_http.WARM)
            return 1

        async def no_dial(*args, **kwargs):
            self.fail("dial on a warm two-voter path")

        slow = [asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"})) for _ in range(2)]
        try:
            async with self.pool.keep_warm(warm), asyncio.timeout(5):
                while self.held < 2:
                    await asyncio.sleep(.01)
                sockets = {r[1] for r in self.requests}
                self.assertEqual(len(sockets), 2)
                with patch.object(httpcore.AnyIOBackend, "connect_tcp", no_dial):
                    replies = await asyncio.gather(*(self.request(**{"x-fresh": str(i)}) for i in range(2)))
                    self.assertTrue(all(r.content == b"ok" and r.http_version == "HTTP/2" for r in replies))
                self.assertFalse(any(t.done() for t in slow))
                fresh = [r for r in self.requests if b"x-fresh" in r[2]]
                self.assertEqual({r[1] for r in fresh}, sockets)
                self.assertEqual(sorted(r[2][b"x-fresh"] for r in fresh), [b"0", b"1"])
                self.assertFalse(any(b"x-hold" in h or b"cookie" in h for _, _, h in fresh))
        finally:
            self.release.set()
            await asyncio.gather(*slow)
        self.assertEqual(self.pool.report()[mesh_http.SURVEY]["standby"], 1)
        self.assertFalse(self.pool.active or self.pool.primary or self.pool.standby.primary)

    async def test_log_page_reuses_idle_standby_while_the_main_survey_is_stalled(self):
        await self.warm_slow_path()
        slow = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"}))
        try:
            await asyncio.wait_for(self.started.wait(), 2)
            self.pool.demand_until = time.monotonic() + 10
            self.assertEqual((await self.request(mesh_http.WARM)).http_version, "HTTP/2")
            other = self.requests[-1][1]
            self.assertNotEqual(other, self.requests[0][1])
            with patch.object(httpcore.AnyIOBackend, "connect_tcp", side_effect=AssertionError("extra dial")):
                self.assertEqual((await self.request(mesh_http.MAINTENANCE)).content, b"ok")
                self.assertEqual(self.requests[-1][1], other)
            self.assertFalse(slow.done())
            self.assertEqual(self.pool.report()[mesh_http.MAINTENANCE]["standby"], 1)
        finally:
            self.release.set()
            await slow

    async def test_slow_handshake_waiters_are_cancel_safe_and_recheck_their_route(self):
        await self.warm_slow_path()
        held = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"}))
        await asyncio.wait_for(self.started.wait(), 1)
        valid = True

        async def pending():
            async with self.pool.borrow(3, lambda: valid, mesh_http.RECOVERY) as client:
                await client.post(self.url + studio_store.RPC, content=b"pending")

        reads = [asyncio.create_task(pending()) for _ in range(2)]
        try:
            await asyncio.sleep(.02)
            self.assertEqual(self.pool.report()[mesh_http.RECOVERY]["reuseWaits"], 2)
            reads[0].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await reads[0]
            valid = False
            self.release.set()
            with self.assertRaises(httpx.RequestError):
                await asyncio.wait_for(reads[1], 1)
            self.assertEqual(len(self.requests), 2)
        finally:
            self.release.set()
            await asyncio.gather(held, *reads, return_exceptions=True)
        self.assertEqual((await self.request(mesh_http.RECOVERY)).content, b"ok")
        self.assertEqual(len(self.requests), 3)

    async def test_retirement_wakes_blocked_read_before_old_handshake_or_reply(self):
        await self.warm_slow_path()
        held = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"}))
        await asyncio.wait_for(self.started.wait(), 1)
        pending = asyncio.create_task(self.request(mesh_http.RECOVERY))
        try:
            await asyncio.sleep(.02)
            self.assertFalse(pending.done())
            await self.pool.retire()
            with self.assertRaises(httpx.RequestError):
                await asyncio.wait_for(pending, 1)
            self.assertFalse(held.done())
            self.assertEqual(len(self.requests), 2)
        finally:
            self.release.set()
            await asyncio.gather(held, pending, return_exceptions=True)

    async def test_slow_legacy_peer_does_not_enable_h2_standby(self):
        self.ctx.set_alpn_protocols([])
        with patch.object(mesh_http, "SLOW_DIAL", 0):
            self.assertEqual((await self.request(mesh_http.WARM)).http_version, "HTTP/1.1")
        self.assertFalse(self.pool.costly())
        self.assertFalse(self.pool.spare_needed())
        self.assertEqual((await self.request(mesh_http.SURVEY)).http_version, "HTTP/1.1")
        self.assertEqual(len({r[1] for r in self.requests}), 1)

    async def test_http1_idle_spare_survives_a_lost_main_connection_without_redial(self):
        self.ctx.set_alpn_protocols([])
        held = asyncio.create_task(self.request(mesh_http.WARM, **{"x-hold": "yes", "connection": "close"}))
        try:
            await asyncio.wait_for(self.started.wait(), 1)
            response = await self.request(mesh_http.SURVEY)
            self.assertEqual(response.http_version, "HTTP/1.1")
            spare = self.requests[-1][1]
            self.assertNotEqual(spare, self.requests[0][1])
        finally:
            self.release.set()
            await held

        async def no_dial(*args, **kwargs):
            self.fail("A verified HTTP/1.1 connection was already idle")

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", no_dial):
            for lane in (mesh_http.RECOVERY, mesh_http.INTERACTIVE):
                result = await asyncio.wait_for(self.request(lane, **{"x-new": lane}), 1)
                self.assertEqual((result.content, self.requests[-1][1]), (b"ok", spare))
                self.assertEqual(self.requests[-1][2].get(b"x-new"), lane.encode())
                self.assertNotIn(b"cookie", self.requests[-1][2])
        self.assertEqual(len(self.requests), 4)

    async def test_short_recovery_can_reuse_a_finishing_survey_without_blocking_interactive(self):
        await self.request(mesh_http.WARM)
        first = self.requests[0][1]
        held = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"}))
        await asyncio.wait_for(self.started.wait(), 1)

        async def no_dial(*args, **kwargs):
            self.fail("The survey was about to finish on a warm H2 socket")

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", no_dial):
            read = asyncio.create_task(self.request(mesh_http.RECOVERY))
            try:
                await asyncio.sleep(.02)
                self.assertFalse(read.done())
                reply = await asyncio.wait_for(self.request(), 1)
                self.assertEqual(reply.http_version, "HTTP/2")
                self.assertFalse(held.done())
            finally:
                self.release.set()
                await held
                await read
        self.assertEqual(len(self.requests), 4)
        self.assertTrue(all(item[1] == first for item in self.requests))

    async def test_recovery_can_wait_for_warmup_and_survey_in_its_existing_budget(self):
        async def preheat():
            async with self.pool.borrow(3, lambda: True, mesh_http.WARM, bootstrap=True) as session:
                await session.get(self.url + "/hello", headers={"x-hold": "yes"})

        warm = asyncio.create_task(preheat())
        await asyncio.wait_for(self.started.wait(), 1)
        survey = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"}))
        try:
            async with asyncio.timeout(2):
                while self.held < 2:
                    await asyncio.sleep(.01)
            self.assertEqual(self.pool.primary, 2)
            recovery = asyncio.create_task(self.request(mesh_http.RECOVERY))
            await asyncio.sleep(.05)
            self.assertFalse(recovery.done())
            self.assertEqual(len(self.requests), 2)
        finally:
            self.release.set()
            await asyncio.gather(warm, survey)
        self.assertEqual((await recovery).http_version, "HTTP/2")
        self.assertEqual(len({item[1] for item in self.requests}), 1)
        self.assertFalse(self.pool.primary or self.pool.bootstrap)

    async def test_reheat_on_separate_pool_does_not_share_a_pending_primary_handshake(self):
        opened = asyncio.Event()
        original = httpcore.AnyIOBackend.connect_tcp

        async def stall(backend, *args, **kw):
            if not opened.is_set():
                opened.set()
                await self.release.wait()
            return await original(backend, *args, **kw)

        with patch.object(httpcore.AnyIOBackend, "connect_tcp", stall):
            first = asyncio.create_task(self.request(mesh_http.RECOVERY))
            try:
                await asyncio.wait_for(opened.wait(), 1)
                async with self.pool.borrow(3, lambda: True, mesh_http.WARM, bootstrap=True) as session:
                    result = await session.get(self.url + "/hello")
                    self.assertEqual(result.http_version, "HTTP/1.1")
                    self.assertFalse(self.pool.bootstrap)
                    self.assertTrue(self.pool.opening)
                    actual = await asyncio.wait_for(self.request(mesh_http.SURVEY), 1)
                    self.assertEqual(actual.http_version, "HTTP/1.1")
                    self.assertFalse(first.done())
            finally:
                self.release.set()
                await first
        self.assertFalse(self.pool.opening or self.pool.bootstrap or self.pool.active)

    async def test_retiring_a_route_while_waiting_for_idle_never_sends_the_queued_probe(self):
        await self.request(mesh_http.WARM)
        held = asyncio.create_task(self.request(mesh_http.SURVEY, **{"x-hold": "yes"}))
        try:
            await asyncio.wait_for(self.started.wait(), 1)
            read = asyncio.create_task(self.request(mesh_http.RECOVERY))
            await asyncio.sleep(.02)
            await self.pool.retire()
        finally:
            self.release.set()
            await held
        with self.assertRaises(httpx.RequestError):
            await read
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.pool.active, 0)

    async def test_noncontrol_paths_do_not_reach_the_dispatcher(self):
        async with self.pool.borrow(3, lambda: True, mesh_http.WARM) as session:
            for method, path in (("GET", "/mcp"), ("POST", "/hello"), ("GET", studio_store.RPC),
                                 ("POST", "/anything" + studio_store.RPC), ("GET", "/overview")):
                r = await session.request(method, self.url + path)
                self.assertEqual((r.http_version, r.status_code), ("HTTP/2", 403))
            self.assertFalse(self.requests)
            relay = studio_mesh.Route(tuple(x * 32 for x in "abc"), "f" * 64)
            self.assertEqual((await session.post(self.url + relay.encode(studio_store.RPC))).status_code, 200)
            self.assertEqual((await session.get(self.url + "/hello")).status_code, 200)
            self.assertEqual(len(self.requests), 2)

    async def test_wrong_leaf_fails_without_sending_any_headers_or_falling_back(self):
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        def errors(loop, record):
            if not (isinstance(record.get("exception"), ConnectionResetError)
                    and record.get("message", "").startswith("Error on transport creation")):
                (previous or (lambda loop, context: loop.default_exception_handler(context)))(loop, record)

        loop.set_exception_handler(errors)
        self.addCleanup(loop.set_exception_handler, previous)
        _, wrong = lan_mesh.credentials()
        await self.pool.retire()
        self.pool = mesh_http.control_pool(replace(self.route, control=lan_mesh.pinned(wrong)))
        with self.assertRaises(httpx.ConnectError):
            await self.request()
        self.assertFalse(self.requests or self.pool.opening or self.pool.report()[mesh_http.INTERACTIVE]["independent"])
        self.assertEqual(self.route.control.verify_mode, ssl.CERT_REQUIRED)

    async def test_disconnect_during_read_releases_stream_and_connection_without_a_late_send(self):
        slow = asyncio.create_task(self.request(**{"x-hold": "yes"}))
        try:
            await asyncio.wait_for(self.started.wait(), 1)
            await self.pool.pool.aclose()
            async with asyncio.timeout(1):
                while not all(w.is_closing() for w in self.listener.active):
                    await asyncio.sleep(.01)
            self.release.set()
            await self.listener.drain()
            self.assertFalse(self.listener.active or self.state.tasks)
        finally:
            self.release.set()
            slow.cancel()
            await asyncio.gather(slow, return_exceptions=True)

    async def test_delayed_probe_uses_other_tls_socket_once_and_never_queues(self):
        self.assertIsNone(self.pool.probe())
        await self.warm_slow_path()
        self.pool.latency.clear()
        self.pool.latency.extend([.02, .03, .04, 3.2])
        self.assertIsNone(self.pool.probe())
        self.pool.latency.extend([.20] * 10)
        probe = self.pool.probe()
        self.assertAlmostEqual(probe.delay, .34)
        self.assertIsNone(probe.spare())  # don't start a known slow dial
        await self.request(mesh_http.WARM)
        self.pool.demand_until = time.monotonic() + 10
        await self.request(mesh_http.WARM)
        self.assertTrue(self.pool.standby.idle())

        async def delayed():
            async with self.pool.borrow(3, lambda: True, mesh_http.INTERACTIVE, probe=probe) as client:
                await client.post(self.url + studio_store.RPC, content=b"held", headers={"x-hold": "yes"})

        task = asyncio.create_task(delayed())
        try:
            await asyncio.wait_for(self.started.wait(), 1)
            first = self.requests[-1]
            self.assertIsNot(probe.spare(), probe.first)
            async with self.pool.borrow(3, lambda: True, mesh_http.HEDGE, probe=probe) as client:
                with self.assertRaises(mesh_http.NoSpare):
                    async with self.pool.borrow(3, lambda: True, mesh_http.HEDGE, probe=probe):
                        self.fail("queued a second backup")
                res = await client.post(self.url + studio_store.RPC, content=b"fresh", headers={"x-fresh":"yes"})
                self.assertEqual(res.content, b"ok")
                self.assertEqual(res.http_version, "HTTP/2")
            self.assertIsNone(probe.spare())  # cooldown
            self.assertNotEqual(first[1], self.requests[-1][1])
            self.assertNotIn(b"x-hold", self.requests[-1][2])
            self.assertNotIn(b"cookie", self.requests[-1][2])
            self.assertFalse(task.done())
        finally:
            task.cancel()
            self.release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.pool.active or self.pool.primary or self.pool.standby.primary)
        self.assertFalse(self.pool.slots[mesh_http.HEDGE].locked())
        self.assertEqual(self.pool.report()[mesh_http.HEDGE]["queued"], 0)

    async def test_unblocked_standby_can_rescue_a_slow_probe_without_waiting_for_another_round(self):
        await self.warm_slow_path()
        self.pool.demand_until = time.monotonic() + 10
        await self.request(mesh_http.WARM)
        self.pool.latency.extend([.45] * 8)
        probe = self.pool.probe()
        original = asyncio.get_running_loop().create_future()
        async with self.pool.borrow(3, lambda: True, mesh_http.INTERACTIVE, probe=probe):
            self.assertIs(probe.first, self.pool)
            async with self.pool.borrow(3, lambda: True, mesh_http.SURVEY):
                self.assertTrue(self.pool.standby.primary)
                self.assertIsNone(probe.spare())
                waiting = asyncio.create_task(probe.wait_spare(original, .5))
                await asyncio.sleep(.02)
                self.assertFalse(waiting.done())
                self.assertFalse(self.pool.slots[mesh_http.HEDGE].locked())
            self.assertTrue(await waiting)
            self.assertIs(probe.spare(), self.pool.standby)
            self.assertFalse(original.done())
        original.cancel()

    async def test_busy_standby_cannot_delay_first_reply_or_own_a_request_after_cancellation(self):
        await self.warm_slow_path()
        self.pool.demand_until = time.monotonic() + 10
        await self.request(mesh_http.WARM)
        self.pool.latency.extend([.45] * 8)
        probe = self.pool.probe()
        original = asyncio.get_running_loop().create_future()
        async with self.pool.borrow(3, lambda: True, mesh_http.INTERACTIVE, probe=probe):
            async with self.pool.borrow(3, lambda: True, mesh_http.SURVEY):
                self.assertFalse(await probe.wait_spare(original, .01))
                waiting = asyncio.create_task(probe.wait_spare(original, 2))
                await asyncio.sleep(.02)
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting
                self.assertFalse(original.done())
                waiting = asyncio.create_task(probe.wait_spare(original, 2))
                await asyncio.sleep(.02)
                original.set_result(None)
                self.assertFalse(await asyncio.wait_for(waiting, .25))
            self.assertFalse(self.pool.report()[mesh_http.HEDGE]["requests"])
        self.assertFalse(self.pool.active or self.pool.primary or self.pool.standby.primary)

    async def test_response_and_changed_route_prevent_speculation(self):
        await self.request(mesh_http.WARM)
        self.pool.latency.extend([.45] * 8)
        probe = self.pool.probe()
        self.assertIsNotNone(probe)
        async with self.pool.borrow(3, lambda: True, mesh_http.RECOVERY, probe=probe) as client:
            async with client.stream("POST", self.url + studio_store.RPC, content=b"fresh") as response:
                self.assertTrue(probe.responded)
                self.assertIsNone(probe.spare())
                self.assertEqual(await response.aread(), b"ok")
        self.assertFalse(self.pool.recovery_streams)
        with self.assertRaises(mesh_http.NoSpare):
            async with self.pool.borrow(3, lambda: True, mesh_http.HEDGE, probe=probe):
                self.fail("second request after headers")
        with self.assertRaises(httpx.RequestError):
            async with self.pool.borrow(3, lambda: False, mesh_http.HEDGE, probe=probe):
                self.fail("invalid route")
        self.assertEqual(len(self.requests), 2)
        self.assertFalse(self.pool.active)
        self.assertFalse(self.pool.slots[mesh_http.HEDGE].locked())

    async def test_cancel_during_pool_shutdown_still_closes_all_detached_sockets(self):
        # httpcore removes its entire closing list before awaiting the first
        # close. A second route change can cancel the retire task at that point.
        pool = self.pool.secondary
        async with pool.borrow(3, lambda: True) as session:
            calls = [asyncio.create_task(session.post(self.url + studio_store.RPC,
                     headers={"x-hold": "yes"}, content=b"read")) for _ in range(2)]
            try:
                async with asyncio.timeout(2):
                    while self.held != 2:
                        await asyncio.sleep(.01)
            finally:
                self.release.set()
                await asyncio.gather(*calls)
        conns = list(pool.pool._pool.connections)
        self.assertEqual(len(conns), 2)
        entered, proceed = asyncio.Event(), asyncio.Event()
        first_close = conns[0].aclose

        async def closing():
            await first_close()
            entered.set()
            await proceed.wait()

        try:
            with patch.object(conns[0], "aclose", closing):
                owner = asyncio.create_task(pool.retire())
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    owner.cancel()
                finally:
                    proceed.set()
                    await asyncio.gather(owner, return_exceptions=True)
                self.assertTrue(owner.cancelled())
                self.assertTrue(all(c.is_closed() for c in conns))
        finally:
            await asyncio.gather(*(c.aclose() for c in conns))
