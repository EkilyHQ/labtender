"""Real loopback TLS reuse plus deterministic overlay session lifecycle checks."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import unittest
from unittest.mock import AsyncMock, Mock

import httpx

import lan_mesh
import mesh
import mesh_http


class OverlayHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_pinned_socket_reused_but_no_cookie_or_header_reuse(self):
        server_context, der = lan_mesh.credentials()
        requests, writers = [], []
        closed = asyncio.Event()

        async def serve(reader, writer):
            writers.append(writer)
            try:
                while True:
                    req = await reader.readuntil(b"\r\n\r\n")
                    requests.append(req.lower())
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nSet-Cookie: session=test\r\n\r\nok")
                    await writer.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()
                closed.set()

        server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=server_context)
        async with server:
            url = "https://127.0.0.1:%d/status" % server.sockets[0].getsockname()[1]
            transport = mesh_http.Background(lan_mesh.pinned(der))
            try:
                for nonce in ("first", "second", "third"):
                    async with transport.borrow(2, lambda: True) as http:
                        result = await http.get(url, headers={"X-Lab-Stamp": nonce})
                        self.assertEqual(result.content, b"ok")
            finally:
                await transport.retire()
            await asyncio.wait_for(closed.wait(), 2)
        self.assertEqual(len(writers), 1)
        self.assertEqual(len(requests), 3)
        self.assertNotIn(b"cookie:", b"".join(requests))
        self.assertIn(b"x-lab-stamp: second", requests[1])
        self.assertNotIn(b"first", requests[1])

    async def test_pool_does_not_reuse_a_pin_after_rotation(self):
        context, _ = lan_mesh.credentials()
        _, wrong = lan_mesh.credentials()
        # asyncio debug mode reports the expected rejection at the server too.
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()

        def handshake_error(loop, record):
            if (isinstance(record.get("exception"), ConnectionResetError)
                    and record.get("message", "").startswith("Error on transport creation")):
                return
            if previous:
                previous(loop, record)
            else:
                loop.default_exception_handler(record)

        loop.set_exception_handler(handshake_error)
        self.addCleanup(loop.set_exception_handler, previous)
        server = await asyncio.start_server(lambda _, w: w.close(), "127.0.0.1", 0, ssl=context)
        pool = mesh_http.Background(lan_mesh.pinned(wrong))
        self.addAsyncCleanup(pool.retire)
        async with server, pool.borrow(2, lambda: True) as client:
            with self.assertRaises(httpx.ConnectError) as raised:
                await client.get("https://127.0.0.1:%d/" % server.sockets[0].getsockname()[1])
            self.assertFalse(mesh.transport_loss(raised.exception))

    async def test_queued_request_checks_membership_again_after_wait(self):
        pool = mesh_http.Background(lan_mesh.pinned(lan_mesh.credentials()[1]))
        self.addAsyncCleanup(pool.retire)
        allowed = True

        async def queued():
            async with pool.borrow(5, lambda: allowed):
                self.fail("a queued operation ran with a revoked route")

        async with AsyncExitStack() as stack:
            for _ in range(2):
                await stack.enter_async_context(pool.borrow(5, lambda: True))
            third = asyncio.create_task(queued())
            await asyncio.sleep(0)
            self.assertFalse(third.done())
            allowed = False
        with self.assertRaises(httpx.RequestError):
            await third

    async def test_retirement_drains_existing_borrowers_and_refuses_new_work(self):
        pool = mesh_http.Background(lan_mesh.pinned(lan_mesh.credentials()[1]))
        pool.pool.aclose = AsyncMock(wraps=pool.pool.aclose)
        async with pool.borrow(3, lambda: True):
            await pool.retire()
            pool.pool.aclose.assert_not_awaited()
            with self.assertRaises(httpx.RequestError):
                async with pool.borrow(3, lambda: True):
                    self.fail()
        pool.pool.aclose.assert_awaited_once()

    def test_uploads_action_and_changed_identity_do_not_borrow(self):
        room = mesh.Mesh(None, {}, None)
        peer = mesh.Machine("A", "owner", "127.0.0.1", "example")
        link = room.state.setdefault("links", {}).setdefault(peer.id, {})
        pool = Mock()
        room.background[peer.id] = (peer, link, pool)
        room.client = Mock()
        for path in [mesh.UPLOAD, mesh.START_LOCK, "/manage/reprint/start"]:
            self.assertIs(room.background_client(peer, 3, bool, "POST", path), room.client.return_value)
        pool.borrow.assert_not_called()
        self.assertIs(room.background_client(peer, 3, bool, "POST", mesh.studio_store.RPC), pool.borrow.return_value)
        self.assertIs(room.background_client(replace(peer), 3, bool, "GET", mesh.BACKUP), room.client.return_value)
        room.links[peer.id] = {}
        self.assertIs(room.background_client(peer, 3, bool, "GET", mesh.BACKUP), room.client.return_value)
        pool.borrow.assert_called_once()

    async def test_renewal_delivers_own_nonce_once_including_denial(self):
        opened = []
        async def handler(request):
            opened.append(request.headers["x-lab-stamp"])
            return httpx.Response(403, content=b"denied")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            pending = mesh_http.Renewal()
            self.addAsyncCleanup(pending.close)
            for nonce in ("staged", "duplicate"):
                pending.start(http, "https://example.invalid/", {"x-lab-stamp": nonce})
            await pending.pending
            self.assertTrue(pending.ready)
            self.assertFalse(pending.dial_failed(mesh.transport_loss))
            async with pending.stream(http, "https://example.invalid/", {}) as (res, signed):
                self.assertEqual(res.status_code, 403)
                self.assertEqual(signed["x-lab-stamp"], opened[0])
            self.assertTrue(res.is_closed)
            self.assertEqual(opened, ["staged"])

    async def test_unsuccessful_replacement_does_not_end_active_subscription(self):
        async def fail(_):
            raise httpx.ReadTimeout("fixture")
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as http:
            renewal = mesh_http.Renewal()
            renewal.start(http, "https://example.invalid/", {})
            await asyncio.gather(renewal.pending, return_exceptions=True)
            self.assertTrue(renewal.dial_failed(mesh.transport_loss))
            self.assertIsNone(renewal.pending)

    async def test_cancel_releases_pending_response_and_active_dial(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def hang(_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async with httpx.AsyncClient(transport=httpx.MockTransport(hang)) as http:
            renewal = mesh_http.Renewal()
            renewal.start(http, "https://example.invalid/", {})
            await asyncio.wait_for(started.wait(), 2)
            await renewal.close()
            self.assertTrue(cancelled.is_set())
        response = httpx.Response(200, stream=httpx.ByteStream(b"body"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as http:
            renewal.start(http, "https://example.invalid/", {})
            await renewal.pending
            self.assertFalse(response.is_closed)
            await renewal.close()
            self.assertTrue(response.is_closed)
