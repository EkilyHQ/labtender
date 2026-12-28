"""Overlay recovery must never bestow authorization or carry a vote across rounds."""
import asyncio
import hashlib
import ipaddress
import json
import socket
import ssl
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx

import lan_mesh
import mesh
import mesh_http
import mesh_overlay
import studio_recovery
import test_direct_mesh
from studio_catalog import row_id
from studio_consensus import Unavailable
from test_mesh import B, choice
from test_studio_center import Lab


class Handshake(unittest.IsolatedAsyncioTestCase):
    def test_leaf_must_be_the_only_anchor_with_required_verification(self):
        ctx = lan_mesh.empty_trust_store()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(ctx.cert_store_stats()["x509"], 0)
        _, leaf = lan_mesh.credentials()
        lan_mesh.bind_leaf(ctx, leaf)
        with self.assertRaises(ValueError):
            lan_mesh.bind_leaf(ctx, lan_mesh.credentials()[1])
        self.assertEqual(ctx.cert_store_stats()["x509"], 1)
        unverified = lan_mesh.empty_trust_store()
        unverified.verify_mode = ssl.CERT_NONE
        with self.assertRaises(ValueError):
            lan_mesh.bind_leaf(unverified, leaf)

    async def test_cancel_during_tls_closes_tcp_before_gc(self):
        opened = asyncio.Event()
        closed = asyncio.Event()

        async def blackhole(reader, writer):
            try:
                while await reader.read(65536):
                    opened.set()
            finally:
                writer.close()
                closed.set()

        server = await asyncio.start_server(blackhole, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        if hasattr(server, "close_clients"):
            self.addCleanup(server.close_clients)
        self.addCleanup(server.close)
        pool = mesh_http.Background(lan_mesh.pinned(lan_mesh.credentials()[1]),
                                    lanes=mesh_http.CONTROL_LIMITS)
        self.addAsyncCleanup(pool.retire)

        async def hold():
            async with pool.borrow(20, lambda: True, mesh_http.RECOVERY) as client:
                await client.get("https://127.0.0.1:%d/never" % server.sockets[0].getsockname()[1])

        task = asyncio.create_task(hold())
        try:
            await asyncio.wait_for(opened.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(closed.wait(), .6)
            self.assertEqual(pool.active, 0)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class Certificates(unittest.IsolatedAsyncioTestCase):
    setUp = test_direct_mesh.Routes.setUp
    client = test_direct_mesh.Routes.client
    route = test_direct_mesh.Routes.route

    async def asyncSetUp(self):
        test_direct_mesh.Routes.enable(self)
        await test_direct_mesh.Routes.pair(self)
        left, right = self.left, self.right
        self.pk, = left.links
        left.transport = None
        left.clear_direct()
        right.clear_direct()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.enterContext(patch.object(lan_mesh, "PORT", port))
        self.enterContext(patch.object(mesh, "NET", ipaddress.ip_network("127.0.0.0/8")))
        right.direct.nics = []
        right.tail = replace(B, ip="127.0.0.1")
        right.direct.overlay = right.tail.ip
        await right.direct.open()
        self.addAsyncCleanup(right.direct.close)
        left.change(dict(choice(left.status()["peers"][0], "overlay"), ip=right.tail.ip))

    def expect_aborted_handshake(self):
        # The listener also sees the client rejecting a changed certificate
        # or retiring a speculative TCP socket before TLS begins.
        loop = asyncio.get_running_loop()
        old = loop.get_exception_handler()

        def handler(loop, record):
            if (isinstance(record.get("exception"), ConnectionResetError)
                    and record.get("message", "").startswith("Error on transport creation")):
                return
            if old:
                old(loop, record)
            else:
                loop.default_exception_handler(record)

        loop.set_exception_handler(handler)
        self.addCleanup(loop.set_exception_handler, old)

    async def test_delayed_leaf_retires_only_speculative_tcp_then_reuses_discovery(self):
        self.expect_aborted_handshake()
        release = asyncio.Event()
        original = mesh_overlay.certificate
        probe_direct = self.left.probe_direct
        expired = asyncio.Event()

        async def observe(*args, **kwargs):
            try:
                return await probe_direct(*args, **kwargs)
            except mesh_overlay.PreconnectExpired:
                expired.set()
                raise

        async def held(ip):
            leaf = await original(ip)
            await release.wait()
            return leaf

        with (patch.object(mesh_overlay, "certificate", side_effect=held) as discovery,
              patch.object(self.right, "direct_hello", wraps=self.right.direct_hello) as hello,
              patch.object(self.left, "probe_direct", wraps=observe) as probe):
            worker = asyncio.create_task(self.left.probe_overlay(self.pk))
            try:
                # Start-up load can delay TCP long enough that sleeping from
                # task creation never exercises the real 2s preconnect limit.
                await asyncio.wait_for(expired.wait(), 6)
                hello.assert_not_called()
                self.assertFalse(worker.done())
                release.set()
                await asyncio.wait_for(worker, 2)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            discovery.assert_awaited_once()
            hello.assert_called_once()
            self.assertEqual(probe.await_count, 2)
        self.assertTrue(self.left.trusted(self.pk))
        self.assertTrue(await self.left.pull(self.pk))

    async def test_control_headers_wait_for_primary_proof_and_late_authorization_change(self):
        await self.left.probe_overlay(self.pk)
        for allow in (False, True):
            dial = mesh_overlay.Dial(self.left, self.pk)
            route = self.left.visible[self.pk].direct
            with patch.object(self.right, "direct_hello", wraps=self.right.direct_hello) as hello:
                warm = mesh_overlay.Warmup(dial, route)
                try:
                    async with asyncio.timeout(2):
                        while not warm.pool.timings[mesh_http.WARM].samples["tls"]:
                            await asyncio.sleep(.01)
                    hello.assert_not_called()
                    if not allow:
                        self.left.network_generation += 1
                    warm.ready.set()
                    await asyncio.wait_for(warm.worker, 2)
                    self.assertEqual(hello.call_count, int(allow))
                    self.assertEqual(warm.pool.active, 0)
                    if allow:
                        self.assertNotIn("x-lab-members", hello.call_args.args[0].headers)
                finally:
                    await warm.close()
            self.assertFalse(self.left.connected(self.pk))

    async def test_overlapped_reconnect_waits_for_signed_status_and_rechecks_permission(self):
        await self.left.probe_overlay(self.pk)
        route = self.left.visible[self.pk].direct
        link = self.left.links[self.pk]
        for outcome in ("cut", "denied", "changed", "ok"):
            with (self.subTest(outcome=outcome),
                  patch.object(self.left, "can_warm_control", return_value=True) as allowed,
                  patch.object(self.right, "direct_hello", wraps=self.right.direct_hello) as hello):
                pool = mesh_http.control_pool(route)
                renewal = mesh_http.Renewal()
                dial = mesh_overlay.Dial(self.left, self.pk)
                warm = renewal.warmup = mesh_overlay.Warmup(dial, route, pool)
                try:
                    async with asyncio.timeout(2):
                        while not pool.timings[mesh_http.WARM].samples["tls"]:
                            await asyncio.sleep(.01)
                    hello.assert_not_called()
                    if outcome == "ok":
                        self.assertTrue(await self.left.pull(self.pk, renewal=renewal))
                    elif outcome == "cut":
                        await renewal.close()
                    else:
                        if outcome == "changed":
                            allowed.return_value = False
                        else:
                            link["snapshotDenied"] = True
                        renewal.verified()
                    if outcome != "cut":
                        await asyncio.wait_for(warm.worker, 2)
                    await renewal.close()
                    self.assertEqual(hello.call_count, int(outcome == "ok"))
                    self.assertEqual(self.left.connected(self.pk), outcome == "ok")
                    self.assertFalse(pool.retired or pool.active or pool.opening or pool.bootstrap)
                    self.assertFalse(pool.slots[mesh_http.WARM].locked())
                    if outcome == "ok":
                        self.assertTrue(pool.idle())
                        self.assertNotIn("x-lab-members", hello.call_args.args[0].headers)
                finally:
                    link.pop("snapshotDenied", None)
                    await renewal.close()
                    await pool.retire()

    async def test_queued_reheat_skips_new_dial_when_status_has_already_recovered(self):
        await self.left.probe_overlay(self.pk)
        route = self.left.visible[self.pk].direct
        pool = mesh_http.control_pool(route)
        self.addAsyncCleanup(pool.retire)
        dial = mesh_overlay.Dial(self.left, self.pk)
        async with pool.slots[mesh_http.WARM]:
            warm = mesh_overlay.Warmup(dial, route, pool)
            self.addAsyncCleanup(warm.close)
            async with asyncio.timeout(2):
                while not pool.counts[mesh_http.WARM]["queued"]:
                    await asyncio.sleep(.01)
            warm.ready.set()
        await asyncio.wait_for(warm.worker, 1)
        self.assertFalse(pool.timings[mesh_http.WARM].samples["tcp"])
        self.assertFalse(pool.active or pool.bootstrap or pool.retired)
        self.assertFalse(self.left.connected(self.pk))

    async def test_reboot_single_pinned_handshake_and_fresh_challenge(self):
        nonces = []
        respond = self.right.direct_hello

        def hello(request):
            nonces.append(request.headers["x-lab-nonce"])
            return respond(request)

        with patch.object(self.right, "direct_hello", hello):
            await self.left.probe_overlay(self.pk)
            link = self.left.links[self.pk]
            saved = json.loads(self.left.path.read_text())["links"][self.pk]
            self.assertEqual(saved["overlayTLS"], link["overlayTLS"])
            self.assertNotIn("overlayTLS", json.dumps(self.left.status()))
            self.assertFalse(self.left.connected(self.pk))
            self.assertTrue(await self.left.pull(self.pk))
            other = mesh.Mesh(self.left.path, self.left.identity, self.left.persist)
            other.direct = test_direct_mesh.Loopback(other, {}, None)
            other.direct.alive = True
            other.update(None, {})
            self.assertFalse(other.connected(self.pk))
            with patch.object(mesh_overlay, "certificate", side_effect=AssertionError("unnecessary discovery")):
                await other.probe_overlay(self.pk)
            self.assertTrue(other.trusted(self.pk))
            self.assertFalse(other.connected(self.pk))
            self.assertTrue(await other.pull(self.pk))
            self.assertEqual(len(nonces), 2)
            self.assertNotEqual(*nonces)

    async def test_rotated_leaf_falls_back_once_and_rebinds_key(self):
        self.expect_aborted_handshake()
        await self.left.probe_overlay(self.pk)
        before = self.left.links[self.pk]["overlayTLS"]
        self.left.clear_direct()
        await self.right.direct.close()
        await self.right.direct.open()
        with patch.object(mesh_overlay, "certificate", wraps=mesh_overlay.certificate) as discovery:
            await self.left.probe_overlay(self.pk)
        discovery.assert_awaited_once()
        self.assertTrue(await self.left.pull(self.pk))
        self.assertNotEqual(before, self.left.links[self.pk]["overlayTLS"])
        self.assertEqual(self.left.visible[self.pk].direct.pin, self.right.direct.pin)

    async def test_wrong_proof_and_explicit_deny_never_trigger_fallback(self):
        await self.left.probe_overlay(self.pk)
        self.left.clear_direct()
        with patch.object(mesh_overlay, "certificate", side_effect=AssertionError("retried denial")):
            with patch.object(self.right, "key", mesh.X25519PrivateKey.generate()):
                await self.left.probe_overlay(self.pk)
                self.assertNotIn(self.pk, self.left.visible)
            with patch.dict(self.right.links, clear=True):
                with patch.object(self.right, "direct_hello", wraps=self.right.direct_hello) as hello:
                    await self.left.probe_overlay(self.pk)
                hello.assert_called_once()
            self.assertNotIn(self.pk, self.left.visible)
            self.assertFalse(self.left.connected(self.pk))

    async def test_corrupt_scope_and_unwritable_cache_fail_back_to_pinned_proof(self):
        pk = self.pk
        await self.left.probe_overlay(pk)
        self.left.clear_direct()
        before = self.left.links[pk]["overlayTLS"]
        for bad in (None, [], {}, dict(before, leaf="!" * 32), dict(before, leaf="A" * 4096),
                    dict(before, scope="0" * 64)):
            self.left.links[pk]["overlayTLS"] = bad
            with (patch.object(mesh_overlay, "certificate", wraps=mesh_overlay.certificate) as discovery,
                  patch.object(self.left, "persist", side_effect=OSError)):
                await self.left.probe_overlay(pk)
            discovery.assert_awaited_once()
            self.assertTrue(self.left.trusted(pk))
            self.left.clear_direct()

    async def test_late_hello_cannot_repopulate_replaced_pairing_or_interface(self):
        pk = self.pk
        original = self.right.direct_hello
        for mode in ("pair", "network", "pause"):
            def change(req):
                reply = original(req)
                if mode == "pair":
                    self.left.links[pk] = self.left.links[pk].copy()
                elif mode == "network":
                    self.left.clear_direct()
                else:
                    self.left.change({"action": "pause"})
                return reply

            with patch.object(self.right, "direct_hello", change):
                await self.left.probe_overlay(pk)
            self.assertNotIn(pk, self.left.visible)
            self.assertNotIn(pk, self.left.overlay_failures)
            self.assertNotIn("overlayTLS", self.left.links[pk])
            self.assertNotIn(pk, self.left.dialing)


class Majority(Lab):
    async def test_interrupted_signed_body_is_never_forwarded_and_stays_spent(self):
        a, b, _ = await self.start()
        packet, _ = a.channel.packet(b.me, "probe", {})
        original = b.journal.position()
        for method, path, body in (("POST", mesh.studio_store.RPC, packet),
                                   ("GET", mesh.OVERVIEW, b""),
                                   ("POST", mesh.INTRODUCE, b"partial")):
            headers = self.a.sign("b", method, path, body=body)
            headers["host"] = f"{self.b.here.ip}:{mesh.PORT}"
            if path == mesh.INTRODUCE:
                headers["content-type"] = "application/octet-stream"
            scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                     "method": method, "path": mesh.PREFIX + path, "query_string": b"",
                     "server": (self.b.here.ip, mesh.PORT), "client": (self.a.here.ip, 51000),
                     "headers": httpx.Headers(headers).raw}
            read = AsyncMock(side_effect=[
                {"type": "http.request", "body": body[:len(body)//2], "more_body": True},
                {"type": "http.disconnect"}])
            send, handler = AsyncMock(), AsyncMock()
            with patch.object(self.b.workspace, "learn", side_effect=AssertionError("partial proof")):
                await self.b.incoming(scope, read, send, handler, handler)
            self.assertEqual(read.await_count, 2)
            send.assert_not_awaited()
            handler.assert_not_awaited()
            self.assertFalse(self.b.workspace.inflight)
            if path != mesh.INTRODUCE:
                async with self.hosts["b"].raw(self.a.here.ip) as client:
                    res = await client.request(method, mesh.PREFIX + path, content=body, headers=headers)
                    self.assertEqual(res.status_code, 403)
        self.assertEqual(b.journal.position(), original)
        await a.barrier()

    async def test_first_quorum_precedes_laggard_without_forging_a_fresh_barrier(self):
        a, b, c = await self.start()
        a.last_majority = 0
        a.progress.clear()
        slow = asyncio.Event()
        entered = asyncio.Event()
        receive = c.receive

        async def delay(who, method, value):
            if method == "offer":
                entered.set()
                await slow.wait()
            return await receive(who, method, value)

        with patch.object(c, "receive", delay):
            survey = asyncio.create_task(a.sync(background=True))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                async with asyncio.timeout(.8):
                    while not a.can_edit():
                        await asyncio.sleep(.01)
                self.assertFalse(survey.done())
                self.assertFalse(a.progress)
                when = a.last_majority
                with patch.object(a, "call", return_value=None) as reject:
                    with self.assertRaises(Unavailable):
                        await a.barrier()
                self.assertTrue(reject.await_count)
                self.assertEqual({args.args[1] for args in reject.await_args_list}, {"probe"})
            finally:
                slow.set()
                await survey
        self.assertEqual(a.last_majority, when)
        self.assertEqual(set(a.progress), {b.me, c.me})
        await a.barrier()
        self.assertGreater(a.last_majority, when)

    async def test_survey_cannot_reuse_a_previous_round_epoch_or_link(self):
        a, b, c = await self.start()
        a.last_majority = 0
        pos = a.journal.position()
        pk = a.peer(b.me)
        link = self.a.links[pk]
        observe = studio_recovery.Survey(a)
        with patch.object(a.journal, "pending", return_value=True):
            observe.observe(b.me, pos, link)
        self.assertFalse(a.last_majority)
        observe.observe(b.me, [pos[0], "0" * 64], link)
        observe.observe(b.me, pos, link.copy())
        self.assertFalse(a.last_majority)
        self.a.network_generation += 1
        observe.observe(b.me, pos, link)
        self.assertFalse(a.last_majority)
        ahead = studio_recovery.Survey(a)
        ahead.observe(c.me, [pos[0] + 1, "1" * 64], self.a.links[a.peer(c.me)])
        ahead.observe(b.me, pos, link)
        self.assertFalse(a.last_majority)
        late = studio_recovery.Survey(a)
        late.started -= 16
        late.observe(b.me, pos, link)
        self.assertFalse(a.last_majority)
        active = studio_recovery.Survey(a)
        active.observe(b.me, pos, link)
        self.assertTrue(a.last_majority)
        active.observe(c.me, [pos[0] + 1, "1" * 64], self.a.links[a.peer(c.me)])
        self.assertFalse(a.last_majority)

    async def test_nonvoter_needs_two_distinct_live_voters_in_one_round(self):
        centers = await self.start("abcd")
        witness, = [c for c in centers if c.me not in c.state.voters]
        a, b, _ = [c for c in centers if c is not witness]
        witness.last_majority = 0
        position = witness.journal.position()
        a_link = witness.room.links[witness.peer(a.me)]
        b_link = witness.room.links[witness.peer(b.me)]
        first, second = studio_recovery.Survey(witness), studio_recovery.Survey(witness)
        first.observe(a.me, position, a_link)
        first.observe(a.me, position, a_link)
        second.observe(b.me, position, b_link)
        self.assertFalse(witness.can_edit())
        witness.room.links[witness.peer(a.me)] = a_link.copy()
        first.observe(b.me, position, b_link)
        self.assertFalse(witness.can_edit())
        second.observe(a.me, position, witness.room.links[witness.peer(a.me)])
        self.assertTrue(witness.can_edit())

    async def test_slow_voter_does_not_extend_an_early_reply_or_replace_a_newer_barrier(self):
        centers = await self.start("abcd")
        client, = [c for c in centers if c.me not in c.state.voters]
        a, b, c = [other for other in centers if other is not client]
        client.last_majority = 0
        position = client.journal.position()

        def link(member):
            return client.room.links[client.peer(member.me)]

        survey = studio_recovery.Survey(client)
        survey.started -= 7
        survey.observe(a.me, position, link(a))
        self.assertFalse(client.can_edit())
        survey.observe(b.me, position, link(b))
        self.assertTrue(client.can_edit())
        self.assertEqual(client.last_majority, survey.started)
        old = studio_recovery.Survey(client)
        old.observe(a.me, position, link(a))
        await client.barrier()
        latest = client.last_majority
        old.observe(b.me, position, link(b))
        old.observe(c.me, [position[0] + 1, "1" * 64], link(c))
        self.assertEqual(client.last_majority, latest)
        self.assertTrue(client.can_edit())

    async def test_verified_read_hint_is_bounded_by_its_own_start(self):
        client, _ = await self.start("ab")
        original = client.call
        sent = []

        async def measure(*args, **kwargs):
            sent.append(time.monotonic())
            return await original(*args, **kwargs)

        with patch.object(client, "call", measure):
            for recovery in (False, True):
                client.last_majority = 0
                await client._verify_majority(recovery=recovery)
                self.assertTrue(client.can_edit())
                self.assertLessEqual(client.last_majority, sent[-1])

    async def test_slow_or_busy_survey_does_not_block_independent_signed_probe(self):
        a, b, c = await self.start()
        a.last_majority = 0
        a.progress.clear()
        sent = []
        routes = []
        send = self.a.file_request
        waiting = asyncio.Event()
        release = asyncio.Event()

        async def block(*args, **kw):
            method = json.loads(kw["body"])["purpose"]
            sent.append((method, kw.get("control")))
            routes.append(args[0])
            if method == "offer":
                waiting.set()
                await release.wait()
            return await send(*args, **kw)

        with patch.object(self.a, "file_request", block):
            task = asyncio.create_task(a.sync(background=True))
            worker = asyncio.create_task(a.recovery.run())
            try:
                await asyncio.wait_for(waiting.wait(), 1)
                async with asyncio.timeout(1.5):
                    while not a.can_edit():
                        await asyncio.sleep(.02)
                self.assertFalse(task.done() or worker.done())
                self.assertFalse(a.progress)
                self.assertIn(("probe", mesh_http.RECOVERY), sent)
                self.assertIn(("offer", mesh_http.SURVEY), sent)
                self.assertEqual({method for method, _ in sent}, {"offer", "probe"})
                self.assertNotIn(mesh_http.INTERACTIVE, {k for _, k in sent})
                seen = len(sent)
                a.recovery.changed.set()
                # At 0.8 s a still-blocked read may take its one relay path.
                # Force that race instead of depending on the runner's load.
                await asyncio.sleep(.85)
                self.assertEqual(sent[seen:], [("offer", mesh_http.SURVEY)] * (len(sent) - seen))
                self.assertTrue(all(isinstance(r, mesh.studio.Route) for r in routes[seen:]))
                self.assertLessEqual(sent.count(("offer", mesh_http.SURVEY)), 4)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                release.set()
                await task
        self.assertEqual({v.journal.state.head for v in (a, b, c)}, {a.state.head})

    async def test_early_probe_does_not_survive_pause_membership_or_pending_changes(self):
        a, b = await self.start("ab")
        a.last_majority = 0
        old = a.call
        for case in ("network", "link", "pause", "accepted", "epoch", "head", "type"):
            async def change(who, method, value, **kw):
                result = await old(who, method, value, **kw)
                self.assertTrue(result)
                self.assertEqual(kw["traffic"], mesh_http.RECOVERY)
                if case == "network":
                    self.a.network_generation += 1
                if case == "link":
                    pk = a.peer(who)
                    self.a.links[pk] = self.a.links[pk].copy()
                if case == "pause":
                    self.a.state["paused"] = True
                if case == "accepted":
                    pending.return_value = True
                if case == "epoch":
                    result["epoch"] += 1
                if case == "head":
                    result["position"][1] = "0" * 64
                if case == "type":
                    result = ["malformed"]
                return result
            with (patch.object(a, "call", change), patch.object(a.journal, "pending", return_value=False) as pending,
                  patch.dict(self.a.state), patch.dict(self.a.links)):
                with self.assertRaises(Unavailable, msg=case):
                    await a._verify_majority(recovery=True)
            self.assertFalse(a.can_edit(), case)
        self.assertEqual(a.state.head, b.state.head)

    async def test_new_voter_joins_outstanding_read_without_waiting_for_slow_voter(self):
        a, fast, slow = await self.start()
        uid = row_id(a.log.group, "mark", 1)
        entry = dict(id=uid, type="directory", value=dict(holds={}), observed=123,
                     previous=0, scope="studio", files=[], deleted=False)
        with patch.object(a, "call", AsyncMock(return_value=None)):
            await a.catalog.commit([entry], "4"*64)
        self.assertIsNot(a.journal.state, a.state)
        a.last_majority = 0
        fast_key = a.peer(fast.me)
        route = self.a.replica_target
        entered, arrived = asyncio.Event(), asyncio.Event()
        calls = []
        original = a.call

        def target(pk):
            return None if pk == fast_key and not arrived.is_set() else route(pk)

        async def probe(who, method, body, **options):
            self.assertEqual((method, options), ("probe", dict(timeout=3, traffic=mesh_http.RECOVERY)))
            calls.append(who)
            if who == slow.me:
                entered.set()
                await asyncio.Future()
            return await original(who, method, body, **options)

        with patch.object(self.a, "replica_target", target), patch.object(a, "call", probe):
            task = asyncio.create_task(a._verify_majority(recovery=True))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                a.recovery.notify()
                await asyncio.sleep(.02)
                self.assertFalse(task.done() or a.can_edit())
                arrived.set()
                a.reconnected()
                await asyncio.wait_for(task, .8)
                self.assertEqual(calls, [slow.me, fast.me])
                self.assertTrue(a.can_edit())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_late_voter_after_network_change_cannot_complete_a_prior_round(self):
        a, b, _ = await self.start()
        a.last_majority = 0
        route, blocked = self.a.replica_target, a.peer(b.me)
        online = False

        def target(pk):
            return None if pk == blocked and not online else route(pk)

        with patch.object(self.a, "replica_target", target):
            wait = asyncio.create_task(a.recovery.wait_for_voter(
                b.me, a.channel, a.journal.state, self.a.network_generation))
            await asyncio.sleep(.02)
            self.assertFalse(wait.done())
            self.a.network_generation += 1
            online = True
            a.recovery.notify()
            self.assertIsNone(await asyncio.wait_for(wait, .5))
            self.assertFalse(a.can_edit())

    async def test_nonvoting_first_hop_warms_the_signed_voter_only(self):
        a, *others = await self.start("abcd")
        gateway, = (n for n in others if n.me not in a.state.voters)
        pk = a.peer(gateway.me)
        self.wire("a", "a" + pk)
        for k in "bcd":
            self.wire(k, "abcd" if k == pk else "bcd")
        await self.poll("abcd")
        self.assertTrue(self.a.connected(pk))
        self.assertNotIn(gateway.me, a.state.voters)
        a.last_majority = 0
        a.progress.clear()
        a.wake.clear()
        a.recovery.changed.clear()
        with patch.object(self.a, "file_request", wraps=self.a.file_request) as fetch:
            await a.overlay_probe(pk, self.a.visible[pk], self.a.links[pk], True)
        fetch.assert_awaited_once()
        args, kw = fetch.await_args
        self.assertEqual(self.a.studio.gateway(args[0]), pk)
        self.assertEqual(kw["control"], mesh_http.WARM)
        self.assertEqual(json.loads(kw["body"])["purpose"], "probe")
        self.assertTrue(a.wake.is_set() and a.recovery.changed.is_set())
        self.assertFalse(a.can_edit() or a.last_majority or a.progress)
        await a._verify_majority(recovery=True)
        self.assertTrue(a.can_edit())
        self.assertNotIn(gateway.me, a.state.voters)
        self.assertEqual(len(a.state.voters), 3)
        self.wire("a", "a")
        self.assertFalse(a.can_edit())
        self.assertFalse(a.recovery.needed())
        with self.assertRaises(Unavailable):
            await a.barrier()
