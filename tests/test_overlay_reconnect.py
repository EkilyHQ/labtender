"""A replacement may compete for a socket, never for a second HTTP request."""
import asyncio
import ssl
import time
import unittest
from unittest.mock import patch

import httpx
import mesh_http
from test_studio_center import Lab


class Scheduling(Lab):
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
