"""Real loopback TLS reuse plus deterministic overlay session lifecycle checks."""
import asyncio
import json
import ssl
from contextlib import AsyncExitStack
from dataclasses import replace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

import lan_mesh
import mesh
import mesh_http
import test_studio_center
from studio_catalog import row_id


class OverlayHTTP(unittest.IsolatedAsyncioTestCase):
    def test_timeout_during_tls_read_is_loss_but_never_ignore_a_tls_error(self):
        timeout, cancelled = TimeoutError(), asyncio.CancelledError()
        timeout.__cause__ = cancelled
        for signal in (ssl.SSLWantReadError(), ssl.SSLWantWriteError()):
            cancelled.__context__ = signal
            self.assertTrue(mesh.transport_loss(timeout))
            self.assertFalse(mesh.transport_loss(signal))
            signal.__context__ = ssl.SSLCertVerificationError()
            self.assertFalse(mesh.transport_loss(timeout))
        cancelled.__context__ = ssl.SSLError()
        self.assertFalse(mesh.transport_loss(timeout))

    async def test_silent_status_hands_denial_to_normal_verifier_with_its_nonce(self):
        renewal = mesh_http.Renewal()
        self.addAsyncCleanup(renewal.close)
        url = "https://example.invalid/"
        sent = []

        async def handler(request):
            sent.append(request.headers["x-lab-stamp"])
            return httpx.Response(403, stream=httpx.ByteStream(b"denied"))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            def replace_silent():
                renewal.start(http, url, {"x-lab-stamp": "new"})
                return True

            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(1) as deadline:
                    renewal.watch_gap(deadline, .01, 40, replace_silent)
                    await asyncio.sleep(.5)
            self.assertTrue(renewal.ready)
            async with renewal.stream(http, url, {}) as (response, signed):
                self.assertEqual((response.status_code, signed["x-lab-stamp"]), (403, "new"))
            self.assertTrue(response.is_closed)
            self.assertEqual(sent, ["new"])
            self.assertIsNone(renewal.pending)
            self.assertIsNone(renewal.alarm)

    async def test_new_samples_and_route_retirement_cancel_old_alarm_and_handoff(self):
        renewal = mesh_http.Renewal()
        self.addAsyncCleanup(renewal.close)
        ready, allow = asyncio.Event(), asyncio.Event()
        ignored = Mock(return_value=False)

        async def late_reply():
            ready.set()
            await allow.wait()
            return httpx.Response(200), {}

        def replace_silent():
            renewal.pending = asyncio.create_task(late_reply())
            return True

        async with asyncio.timeout(1) as deadline:
            renewal.watch_gap(deadline, .02, 30, ignored)
            renewal.watch_gap(deadline, .001, 30, replace_silent)
            await asyncio.wait_for(ready.wait(), .5)
            # A fresh frame arrived on the original just ahead of the reply.
            renewal.watch_gap(deadline, .05, 30, ignored)
            allow.set()
            await renewal.pending
            await asyncio.sleep(.01)
            await renewal.close()
            await asyncio.sleep(.07)
            ignored.assert_not_called()
            self.assertFalse(deadline.expired())
            self.assertIsNone(renewal.alarm)

    async def test_pairing_change_does_not_extend_silent_stream(self):
        renewal = mesh_http.Renewal()
        self.addAsyncCleanup(renewal.close)
        for gone in (Mock(return_value=False), Mock(side_effect=KeyError("gone"))):
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(1) as deadline:
                    renewal.watch_gap(deadline, .01, 30, gone)
                    await asyncio.sleep(.5)
            gone.assert_called_once()
            self.assertIsNone(renewal.pending)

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
            transport = mesh_http.Background(lan_mesh.pinned(der), lanes=mesh_http.CONTROL_LIMITS)
            try:
                for nonce, lane in zip(("first", "second", "third"),
                                       (mesh_http.WARM, mesh_http.SURVEY, mesh_http.INTERACTIVE), strict=True):
                    async with transport.borrow(2, lambda: True, lane) as http:
                        result = await http.get(url, headers={"X-Lab-Stamp": nonce})
                        self.assertEqual(result.content, b"ok")
            finally:
                await transport.retire()
            await asyncio.wait_for(closed.wait(), 2)
        self.assertEqual(len(writers), 1)
        report = transport.report()
        self.assertEqual(report[mesh_http.WARM]["phases"]["tls"]["samples"], 1)
        self.assertNotIn("tcp", report[mesh_http.SURVEY]["phases"])
        self.assertEqual(report[mesh_http.INTERACTIVE]["phases"]["headers"]["samples"], 1)
        self.assertFalse(any(needle in json.dumps(report) for needle in ("127.0.0.1", "first", "X-Lab-Stamp")))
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
        control = Mock()
        room.background[peer.id] = (peer, link, pool, control)
        room.client = Mock()
        for path in [mesh.UPLOAD, mesh.START_LOCK, "/manage/reprint/start"]:
            self.assertIs(room.background_client(peer, 3, bool, "POST", path), room.client.return_value)
        pool.borrow.assert_not_called()
        self.assertIs(room.background_client(peer, 3, bool, "POST", mesh.studio_store.RPC), pool.borrow.return_value)
        self.assertIs(room.background_client(peer, 3, bool, "POST", mesh.studio_store.RPC, mesh_http.INTERACTIVE),
                      control.borrow.return_value)
        self.assertIs(room.background_client(replace(peer), 3, bool, "POST", mesh.studio_store.RPC, mesh_http.WARM),
                      room.client.return_value)
        control.borrow.assert_called_once_with(3, bool, mesh_http.INTERACTIVE)
        self.assertIs(room.background_client(replace(peer), 3, bool, "GET", mesh.BACKUP), room.client.return_value)
        room.links[peer.id] = {}
        self.assertIs(room.background_client(peer, 3, bool, "GET", mesh.BACKUP), room.client.return_value)
        pool.borrow.assert_called_once()

    async def test_unclaimed_hello_cancelled_before_monitor_is_closed(self):
        room = mesh.Mesh(None, {}, None)
        peer = mesh.Machine("A", "owner", "127.0.0.1", "example", Mock())
        link = room.state.setdefault("links", {}).setdefault(peer.id, {})
        room.visible[peer.id] = peer
        room.trusted = Mock(return_value=True)
        room.probe_direct = AsyncMock()
        transport = Mock(retire=AsyncMock())
        with patch.object(mesh_http, "Background", return_value=transport):
            job = asyncio.create_task(room.offer_connection(peer.id, peer.direct, link))
            try:
                await asyncio.wait_for(room.wake.wait(), 1)
                opening = room.openings[peer.id]
                self.assertTrue(opening.available(peer, link, room.here))
                self.assertFalse(opening.available(replace(peer), link, room.here))
                self.assertFalse(opening.available(peer, dict(link), room.here))
                self.assertFalse(opening.available(peer, link, peer))
            finally:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        self.assertEqual(room.openings, {})
        transport.retire.assert_awaited_once()

    async def test_unverified_challenge_does_not_offer_an_open_socket(self):
        room = mesh.Mesh(None, {}, None)
        room.probe_direct = AsyncMock()
        pool = Mock(retire=AsyncMock())
        with patch.object(mesh_http, "Background", return_value=pool):
            await room.offer_connection("A", Mock(), {})
        pool.retire.assert_awaited_once()
        self.assertFalse(room.openings)

    async def test_control_reservations_survive_cancellation_and_recheck_route(self):
        pool = mesh_http.Background(lan_mesh.pinned(lan_mesh.credentials()[1]), lanes=mesh_http.CONTROL_LIMITS)
        self.addAsyncCleanup(pool.retire)
        allowed = Mock(return_value=True)

        async def queued():
            async with pool.borrow(1, allowed, mesh_http.SURVEY):
                self.fail("survey used a stale route")

        async with AsyncExitStack() as stack:
            for lane, limit in mesh_http.CONTROL_LIMITS.items():
                for _ in range(limit):
                    await asyncio.wait_for(stack.enter_async_context(pool.borrow(4, allowed, lane)), 1)
                with self.assertRaises(TimeoutError):
                    async with asyncio.timeout(.02), pool.borrow(1, allowed, lane):
                        self.fail("request consumed another class's reservation")
                self.assertEqual(pool.counts[lane]["cancelled"], 1)
            self.assertEqual(pool.active, sum(mesh_http.CONTROL_LIMITS.values()))
            self.assertEqual(allowed.call_count, pool.active)
            waiting = asyncio.create_task(queued())
            await asyncio.sleep(0)
            self.assertFalse(waiting.done())
            allowed.return_value = False
        with self.assertRaises(httpx.RequestError):
            await waiting
        async with pool.borrow(1, lambda: True, mesh_http.SURVEY):
            self.assertEqual(pool.active, 1)
        self.assertEqual(pool.active, 0)

    async def test_leaving_route_stops_the_only_outstanding_probe(self):
        pool = mesh_http.Background(lan_mesh.pinned(lan_mesh.credentials()[1]))
        self.addAsyncCleanup(pool.retire)
        entered, left = asyncio.Event(), asyncio.Event()

        async def probe(cold):
            self.assertTrue(cold)
            self.assertFalse(entered.is_set())
            entered.set()
            try:
                await asyncio.Future()
            finally:
                left.set()

        async with pool.keep_warm(probe):
            await asyncio.wait_for(entered.wait(), 1)
        self.assertTrue(left.is_set())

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


class PageRecoveryTests(test_studio_center.Lab):
    async def missing_entry(self):
        a, b = await self.start("ab")
        uid = row_id(b.log.group, "mark", 1)
        entry = dict(id=uid, type="directory", value=dict(holds={}), observed=123,
                     previous=0, scope="studio", files=[], deleted=False)
        with patch.object(b, "call", AsyncMock(return_value=None)):
            await b.catalog.commit([entry], "3"*64)
        self.assertNotEqual(a.journal.events.digest(), b.journal.events.digest())
        return a, b

    async def test_slow_page_leaves_survey_and_explicit_barrier_running(self):
        a, b = await self.missing_entry()
        entered, release = asyncio.Event(), asyncio.Event()
        original = a.room.file_request
        pages = []

        async def slow(*args, **kwargs):
            purpose = json.loads(kwargs["body"])["purpose"]
            if purpose == "data-page":
                self.assertTrue(kwargs.get("repair"))
                self.assertFalse(kwargs.get("control"))
                pages.append(purpose)
                entered.set()
                await release.wait()
            if purpose in ("probe", "offer"):
                self.assertEqual(kwargs.get("control"), mesh_http.INTERACTIVE if purpose == "probe" else mesh_http.SURVEY)
            return await original(*args, **kwargs)

        with (patch.object(a.room, "overlay_read", return_value=True),
              patch.object(a.room, "file_request", side_effect=slow)):
            await asyncio.wait_for(a.sync(background=True), 2)
            worker = a.running["DataRepair"]
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await asyncio.wait_for(a.sync(background=True), 2)
                self.assertIs(worker, a.running["DataRepair"])
                await asyncio.wait_for(a.barrier(), 2)
                self.assertFalse(worker.done())
                self.assertNotEqual(a.journal.events.digest(), b.journal.events.digest())
            finally:
                release.set()
                await asyncio.wait_for(worker, 2)
        self.assertEqual(pages, ["data-page"])
        self.assertEqual(a.journal.events.digest(), b.journal.events.digest())
        self.assertNotIn("DataRepair", a.deferred)

    async def test_pause_after_signed_reply_prevents_late_ingest(self):
        a, b = await self.missing_entry()
        original = a.call
        before = a.journal.events.digest()

        async def pause(who, purpose, value, **opts):
            response = await original(who, purpose, value, **opts)
            if purpose == "data-page":
                self.assertTrue(response["pages"])
                self.assertEqual(opts["timeout"], mesh_http.PAGE_DEADLINE)
                a.room.state["paused"] = True
            return response

        with (patch.dict(a.room.state), patch.object(a.room, "overlay_read", return_value=True),
              patch.object(a, "call", side_effect=pause)):
            await a.sync(background=True)
            await asyncio.wait_for(a.running["DataRepair"], 2)
            self.assertTrue(a.room.paused)
            self.assertNotIn("DataRepair", a.deferred)
            self.assertEqual(before, a.journal.events.digest())
        await a.sync()
        self.assertEqual(a.journal.events.digest(), b.journal.events.digest())

    async def test_disconnect_cancels_pending_repair(self):
        a, _ = await self.missing_entry()
        started = asyncio.Event()

        async def blocked(*_):
            started.set()
            await asyncio.Future()

        with (patch.object(a.room, "overlay_read", return_value=True),
              patch.object(a, "repair_data", side_effect=blocked)):
            await a.sync(background=True)
            worker = a.running["DataRepair"]
            try:
                await asyncio.wait_for(started.wait(), 2)
            finally:
                a.disconnect()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(worker, 2)


class ProbeTests(test_studio_center.Lab):
    async def test_slow_background_survey_does_not_extend_the_barrier(self):
        a, b = await self.start("ab")
        self.assertFalse(a.room.overlay_read(a.peer(b.me)))
        with patch.object(a.room, "overlay_read", return_value=True), patch.object(a, "call", wraps=a.call) as rpc:
            await a.sync()
            await a.barrier()
        deadlines = {item.args[1]: item.kwargs.get("timeout") for item in rpc.await_args_list}
        self.assertEqual(deadlines["offer"], 8)
        self.assertEqual(deadlines["probe"], 3)
        self.assertFalse(any(e["phase"] == "survey" for e in a.room.feed.timing.report(set())))
        reports = a.room.feed.timing.report({b.room.identity["nodeId"]})
        self.assertTrue(any(e["phase"] == "survey" and "reason" not in e for e in reports))

    async def test_warm_probe_only_wakes_the_next_authenticated_survey(self):
        a, b = await self.start("ab")
        pk = a.peer(b.me)
        peer, link = a.room.visible[pk], a.room.links[pk]
        a.last_majority = 0
        a.progress.clear()
        a.wake.clear()
        with patch.object(a.room, "file_request", wraps=a.room.file_request) as fetch:
            await a.overlay_probe(pk, peer, link, True)
        fetch.assert_awaited_once()
        self.assertEqual(fetch.await_args.kwargs["control"], mesh_http.WARM)
        self.assertTrue(a.wake.is_set())
        self.assertFalse(a.last_majority)
        self.assertFalse(a.can_edit())
        self.assertEqual(a.progress, {})
        a.wake.clear()
        await a.overlay_probe(pk, peer, link, False)
        self.assertFalse(a.wake.is_set())
        self.assertFalse(a.can_edit())
        await a.sync()
        self.assertTrue(a.can_edit())

    async def test_no_probe_for_a_changed_link_or_after_loss_of_the_route(self):
        a, b = await self.start("ab")
        pk = a.peer(b.me)
        peer, link = a.room.visible[pk], a.room.links[pk]
        a.wake.clear()
        with patch.object(a.room, "file_request", new_callable=AsyncMock) as fetch:
            await a.overlay_probe(pk, peer, dict(link), True)
            await a.overlay_probe(pk, replace(peer), link, True)
            with patch.object(a.room, "connected", return_value=False):
                await a.overlay_probe(pk, peer, link, True)
        fetch.assert_not_awaited()
        self.assertFalse(a.wake.is_set())

    async def test_late_signed_response_cannot_authorize_or_wake_a_new_pairing(self):
        a, b = await self.start("ab")
        pk = a.peer(b.me)
        peer, link = a.room.visible[pk], a.room.links[pk]
        a.last_majority = 0
        a.wake.clear()
        original = a.room.file_request

        async def rotate(*args, **kwargs):
            reply = await original(*args, **kwargs)
            a.room.links[pk] = dict(link)
            return reply

        with patch.dict(a.room.links), patch.object(a.room, "file_request", side_effect=rotate) as fetch:
            await a.overlay_probe(pk, peer, link, True)
            fetch.assert_awaited_once()
            self.assertIsNot(a.room.links[pk], link)
        self.assertFalse(a.wake.is_set())
        self.assertFalse(a.can_edit())
