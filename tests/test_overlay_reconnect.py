"""A replacement may compete for a socket, never for a second HTTP request."""
import asyncio
import ssl
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import mesh_http
import mesh_overlay
from test_studio_center import Lab


class Scheduling(Lab):
    async def test_isolation_search_outlives_fast_start_but_stops_at_quorum(self):
        centers = await self.start("abcd")
        a = next(c for c in centers if c.me in c.state.voters)
        room, recovery = a.room, a.recovery
        recovery.reset()
        recovery.started -= 1200
        room.quality.clear()
        voter = next(iter(recovery.voter_hosts()))
        other, = set(room.links) - recovery.voter_hosts()
        self.assertFalse(recovery.starting(voter))
        self.assertFalse(a.can_edit())
        with patch("mesh_feed.random.uniform", side_effect=lambda lo, hi: hi):
            self.assertEqual(room.retry_interval(voter, 5, 0), 4)
            self.assertTrue(room.returning_overlay(voter))
            self.assertEqual(room.retry_interval(other, 5, 0), 16)
            self.assertFalse(room.returning_overlay(other))
            room.quality[voter] = dict(seen=time.monotonic() - 1200)
            self.assertEqual(room.retry_interval(voter, 5, 2), 2)
            self.assertTrue(room.returning_overlay(voter))
            room.state["paused"] = True
            self.assertIsNone(recovery.search_budget(voter))
            room.state.pop("paused")
            await a.barrier()
            self.assertTrue(recovery.confirmed())
            who = next(k for k in a.state.voters if k != a.me and a.peer(k) == voter)
            self.assertTrue(recovery.confirm(time.monotonic(), {who}))
            self.assertEqual(room.retry_interval(voter, 5, 0), 16)
            self.assertFalse(room.returning_overlay(voter))
            room.network_generation += 1
            self.assertFalse(recovery.confirmed())
            self.assertEqual(room.retry_interval(voter, 5, 0), 4)
            sleeping, = recovery.voter_hosts() - {voter}
            self.assertEqual(room.retry_interval(sleeping, 5, 0), 16)
            self.assertFalse(recovery.confirmed())

    async def test_search_scales_with_council_and_stays_off_without_a_channel(self):
        a, *_ = await self.start()
        r = a.recovery
        r.reset()
        with patch.object(r, "voter_hosts", return_value=set("bcdefg")):
            self.assertEqual(r.search_budget("b"), 9)
            self.assertIsNone(r.search_budget("h"))
        with patch.object(r, "voter_hosts", return_value=set("bcdefghijklm")):
            self.assertEqual(r.search_budget("b"), 16)
        a.disconnect()
        self.assertIsNone(r.search_budget("b"))

    async def test_no_recent_sample_can_speed_discovery_but_never_supply_authority(self):
        centers = await self.start("abcd")
        a = next(c for c in centers if c.me in c.state.voters)
        r = a.recovery
        r.reset()
        a.room.quality.clear()
        voter = next(iter(r.voter_hosts()))
        other, = set(a.room.links) - r.voter_hosts()
        self.assertTrue(r.starting(voter))
        self.assertFalse(r.starting(other))
        self.assertFalse(a.can_edit() or r.confirmed())
        self.assertFalse(a.room.quality)
        r.started -= 181
        self.assertFalse(r.starting(voter))
        r.reset()
        await a.barrier()
        self.assertTrue(r.confirmed())
        self.assertFalse(r.starting(voter))
        a.room.quality[voter] = dict(seen=time.monotonic())
        a.room.links[voter]["snapshotDenied"] = True
        with patch("mesh_feed.random.uniform", side_effect=lambda lo, hi: hi):
            self.assertEqual(a.room.retry_interval(voter, 5, 1.), 16)


class Reconnect(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent, self.started, self.open = [], 0, set()
        self.allowed = True
        self.headers = {"x-lab-test": "one"}
        self.enterContext(patch.object(mesh_http, "RECONNECT_INTERVALS", (.025, .03, .03)))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(self.serve), trust_env=False))
        self.url = "https://test.invalid/overview"

    async def serve(self, request):
        trace = request.extensions["trace"]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["x-lab-test"], "one")
        self.started += 1
        leg = self.started
        self.open.add(leg)
        try:
            self.assertLessEqual(len(self.open), 2)
            await trace("connection.connect_tcp.started", {})
            if leg == 1 and getattr(self, "tls_stalled", False):
                await trace("connection.start_tls.started", {})
            await self.handshake(leg)
            await trace("http11.send_request_headers.started", {})
            self.sent.append(leg)
            return await self.answer(leg)
        finally:
            self.open.remove(leg)

    async def answer(self, leg):
        return httpx.Response(200, text=str(leg))

    async def get(self):
        async with asyncio.timeout(2), mesh_http.stream_get(
                self.client, self.url, self.headers, lambda: self.allowed) as response:
            return response.status_code, await response.aread()

    async def test_new_connection_replaces_orphan_and_retires_all_losers(self):
        async def hung(leg):
            if leg < 3:
                await asyncio.Future()
        self.handshake = hung
        self.assertEqual(await self.get(), (200, b"3"))
        self.assertEqual(self.sent, [3])
        self.assertFalse(self.open)

    async def test_a_genuinely_slow_new_tcp_path_outlives_a_stalled_tls_interval(self):
        self.tls_stalled = True
        async def slow(leg):
            if leg == 1:
                await asyncio.Future()
            await asyncio.sleep(.043)
        self.handshake = slow
        self.assertEqual(await self.get(), (200, b"2"))
        self.assertEqual(self.sent, [2])
        self.assertFalse(self.open)

    async def test_original_can_close_during_a_replacement_but_tls_failure_is_final(self):
        for error in (ConnectionResetError, ssl.SSLCertVerificationError):
            self.started = 0
            self.sent.clear()
            started = asyncio.Event()
            async def lost(leg):
                if leg == 1:
                    await started.wait()
                    raise error()
                started.set()
                await asyncio.sleep(.01)
            self.handshake = lost
            if error == ConnectionResetError:
                self.assertEqual(await self.get(), (200, b"2"))
                self.assertEqual(self.sent, [2])
            else:
                with self.assertRaises(error):
                    await self.get()
                self.assertFalse(self.sent)
            self.assertFalse(self.open)

    async def test_a_stale_primary_closing_does_not_strand_a_second_stale_socket(self):
        started = asyncio.Event()

        async def stale(leg):
            if leg == 1:
                await started.wait()
                raise ConnectionResetError
            if leg == 2:
                started.set()
                await asyncio.Future()

        self.handshake = stale
        self.assertEqual(await self.get(), (200, b"3"))
        self.assertEqual(self.sent, [3])
        self.assertFalse(self.open)

    async def test_public_leaf_discovery_keeps_rotating_after_the_first_reset(self):
        first = asyncio.Event()
        pending = set()
        attempts = 0

        async def discover(n):
            pending.add(n)
            try:
                self.assertLessEqual(len(pending), 2)
                if n == 1:
                    await first.wait()
                    raise ConnectionResetError
                if n == 2:
                    first.set()
                    await asyncio.Future()
                return b"leaf"
            finally:
                pending.remove(n)

        def start():
            nonlocal attempts
            attempts += 1
            return asyncio.create_task(discover(attempts))

        async with asyncio.timeout(1):
            self.assertEqual(await mesh_http.race_handshake(start, lambda: True), b"leaf")
        self.assertFalse(pending)
        self.assertEqual(attempts, 3)

    async def test_simultaneous_connections_can_send_only_once(self):
        arrived = asyncio.Event()
        async def tie(leg):
            if leg == 2:
                arrived.set()
            await arrived.wait()
        self.handshake = tie
        self.assertEqual((await self.get())[0], 200)
        self.assertEqual(self.started, 2)
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.open)

    async def test_slow_explicit_denial_never_replays_headers(self):
        async def denied(leg):
            await asyncio.sleep(.1)
            return httpx.Response(403)
        self.handshake = lambda leg: asyncio.sleep(0)
        self.answer = denied
        self.assertEqual(await self.get(), (403, b""))
        self.assertEqual(self.started, 1)
        self.assertEqual(self.sent, [1])

    async def test_healthy_slow_primary_survives_refused_spare(self):
        async def slow(leg):
            if leg == 2:
                raise ConnectionRefusedError
            await asyncio.sleep(.1)
        self.handshake = slow
        self.assertEqual(await self.get(), (200, b"1"))
        self.assertEqual(self.started, 2)
        self.assertEqual(self.sent, [1])

    async def test_stale_tls_can_recover_after_a_refused_replacement(self):
        self.tls_stalled = True

        async def changing(leg):
            if leg == 1:
                await asyncio.Future()
            if leg == 2:
                raise ConnectionRefusedError

        self.handshake = changing
        self.assertEqual(await self.get(), (200, b"3"))
        self.assertEqual(self.sent, [3])
        self.assertFalse(self.open)

    async def test_refusal_during_stale_tls_cannot_loop_or_bypass_a_new_denial(self):
        self.tls_stalled = True

        async def changing(leg):
            if leg == 1:
                await asyncio.Future()
            if leg < 4:
                raise ConnectionResetError
            raise ssl.SSLCertVerificationError()

        self.handshake = changing
        with self.assertRaises(ssl.SSLCertVerificationError):
            await self.get()
        self.assertEqual(self.started, 4)
        self.assertFalse(self.sent or self.open)

    async def test_certificate_error_and_route_change_both_fail_closed(self):
        async def reject(leg):
            if leg == 1:
                await asyncio.Future()
            raise httpx.ConnectError("changed") from ssl.SSLCertVerificationError()
        self.handshake = reject
        with self.assertRaises(httpx.ConnectError):
            await self.get()
        self.assertFalse(self.open or self.sent)
        async def obsolete(leg):
            self.allowed = False
        self.handshake = obsolete
        with self.assertRaises(httpx.RequestError):
            await self.get()
        self.assertFalse(self.open or self.sent)

    async def test_cancel_retires_both_legs(self):
        waiting = asyncio.Event()
        async def wait(leg):
            if leg == 2:
                waiting.set()
            await asyncio.Future()
        self.handshake = wait
        task = asyncio.create_task(self.get())
        try:
            await asyncio.wait_for(waiting.wait(), 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(self.open or self.sent)

    async def test_unknown_transport_never_receives_duplicate(self):
        async def ignore_trace(request):
            self.sent.append(1)
            await asyncio.sleep(.1)
            return httpx.Response(200)
        async with httpx.AsyncClient(transport=httpx.MockTransport(ignore_trace)) as client:
            self.client = client
            self.assertEqual(await self.get(), (200, b""))
        self.assertEqual(self.sent, [1])


class ControlWarmup(unittest.IsolatedAsyncioTestCase):
    """Drive actual HTTPX hooks without a TLS server or a production route."""

    async def asyncSetUp(self):
        self.route = SimpleNamespace(pin="verified", url=lambda path: "https://test.invalid" + path)
        room = SimpleNamespace(
            visible={"b": SimpleNamespace(direct=self.route)}, trusted=lambda pk: True,
            returning_overlay=lambda pk: True, can_warm_control=lambda link: True,
        )
        dial = SimpleNamespace(room=room, pk="b", link={}, current=lambda: True)
        with (patch.object(mesh_http, "control_pool"),
              patch.object(mesh_overlay.Warmup, "prepare", new=self.idle)):
            self.warm = mesh_overlay.Warmup(dial, self.route)
            await self.warm.worker
        self.warm.TLS_WAITS = (.02, .03)
        self.calls = self.sends = 0

    async def idle(self):
        pass

    async def run_hello(self, prepare):
        async def trace(name, info):
            pass

        async def hook(request):
            request.extensions["trace"] = trace
            await self.warm.before_send(request)

        async def serve(request):
            self.calls += 1
            notify = request.extensions["trace"]
            await notify("connection.connect_tcp.started", {})
            await prepare(self.calls, notify)
            await notify("connection.start_tls.complete", {})
            self.warm.ready.set()
            await notify("http2.send_request_headers.started", {})
            self.sends += 1
            await asyncio.sleep(.05)
            return httpx.Response(403)

        async with (asyncio.timeout(1), httpx.AsyncClient(transport=httpx.MockTransport(serve),
                                                         event_hooks={"request": [hook]}) as client):
            await self.warm.hello(client, {})

    async def test_only_a_stuck_pre_http_handshake_can_be_replaced(self):
        async def prepare(n, trace):
            if n == 3:
                await asyncio.sleep(.05)
            await trace("connection.start_tls.started", {})
            if n <= 2:
                await asyncio.Future()

        await self.run_hello(prepare)
        self.assertEqual((self.calls, self.sends), (3, 1))
        self.assertIsNone(self.warm.handshake)

    async def test_verified_replacement_releases_even_the_final_stuck_tls_dial(self):
        self.warm.HANDOFF_GRACE = .02

        async def stuck(n, trace):
            await trace("connection.start_tls.started", {})
            if n == 3:
                self.warm.confirmed()
            await asyncio.Future()

        await self.run_hello(stuck)
        self.assertEqual((self.calls, self.sends), (3, 0))
        self.assertIsNone(self.warm.handshake)

    async def test_verified_replacement_does_not_cancel_tcp_or_a_sent_request(self):
        self.warm.HANDOFF_GRACE = .01

        async def slow(n, trace):
            self.warm.confirmed()
            await asyncio.sleep(.05)
            await trace("connection.start_tls.started", {})
            self.warm.confirmed()

        await self.run_hello(slow)
        self.assertEqual((self.calls, self.sends), (1, 1))
        self.assertIsNone(self.warm.handshake)

    async def test_handoff_never_extends_an_earlier_timeout_or_retries(self):
        async def stuck(n, trace):
            await trace("connection.start_tls.started", {})
            deadline, _ = self.warm.handshake
            stop = deadline.when()
            self.warm.confirmed()
            self.assertEqual(deadline.when(), stop)
            await asyncio.Future()

        await self.run_hello(stuck)
        self.assertEqual((self.calls, self.sends), (1, 0))

    async def test_slow_tcp_slow_refusal_and_tls_rejection_are_not_replayed(self):
        async def slow(n, trace):
            await asyncio.sleep(.05)
            await trace("connection.start_tls.started", {})

        await self.run_hello(slow)
        self.assertEqual((self.calls, self.sends), (1, 1))

        async def denied(n, trace):
            await trace("connection.start_tls.started", {})
            raise ssl.SSLCertVerificationError()

        self.warm.ready.clear()
        with self.assertRaises(ssl.SSLCertVerificationError):
            await self.run_hello(denied)
        self.assertEqual((self.calls, self.sends), (2, 1))

    async def test_authorization_change_suppresses_even_a_second_handshake(self):
        async def revoke(n, trace):
            await trace("connection.start_tls.started", {})
            self.warm.dial.link["snapshotDenied"] = True
            await asyncio.Future()

        await self.run_hello(revoke)
        self.assertEqual((self.calls, self.sends), (1, 0))
