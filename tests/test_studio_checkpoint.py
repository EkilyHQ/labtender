"""Production consensus, signed streams and real SQLite over isolated ASGI hosts."""
import asyncio
from copy import deepcopy
import time
import zlib
from unittest.mock import patch

import mesh_http
import studio_checkpoint as checkpoint
import studio_members as sm
import studio_store as store
import test_membership as membership
from studio_event_fixture import make_events
from studio_consensus import Journal, Unavailable
from studio_plans import Conflict
from test_studio_center import Lab


class CheckpointTests(Lab):
    async def partial(self, n=61):
        a, b, c = await self.start()
        _, rows = make_events(a, 67, pad=850)
        b.journal.events.ingest(rows, witness=a.me)
        if n:
            c.journal.events.ingest(rows[:n], witness=a.me)
        original = a.call

        async def without_c(who, *args, **kwargs):
            if who != c.me:
                return await original(who, *args, **kwargs)

        with patch.object(a, "call", without_c):
            await a.checkpoint()
        self.assertEqual(a.journal.position(), b.journal.position())
        self.assertEqual(c.state.slot + 1, a.state.slot)
        return a, b, c, rows

    async def test_partial_prefix_sends_only_missing_events_while_local_head_changes(self):
        a, b, c, rows = await self.partial()
        initial = c.journal.position()
        payloads = []
        original = a.receive

        async def capture(who, method, body):
            result = await original(who, method, body)
            if method == "page":
                self.assertEqual(body["known"], {a.me: [61, sm.digest(rows[60])]})
                self.assertEqual(set(result), {"zlib"})
                decoded = store.unpack_page(result)
                self.assertEqual(decoded["rows"][0]["value"]["data"],
                                 dict(pageRef=sm.digest(rows[:61]), authors=[a.me], tail=rows[61:]))
                self.assertLess(len(sm.canonical(result)), len(sm.canonical(a.journal.page(initial))) // 10)
                payloads.append(result)
                # A data page reached disk while we waited for log repair.
                c.journal.events.ingest(rows[61:62], witness=a.me)
            return result

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(a, "receive", capture):
            await c.catch_up(a.me, a.journal.position(), background=True)
        self.assertEqual(len(payloads), 1)
        self.assertEqual(c.journal.events.sorted, [])
        self.check_replay((a, b, c))

    async def test_foreign_prefix_or_old_request_gets_full_decision_and_bad_tail_cannot_commit(self):
        a, b, c, rows = await self.partial()
        pos = c.journal.position()
        preview = c.checkpoints.preview()
        for extra in ({}, {"prefix": preview[2]}, {"prefix": sm.digest([]), "known": {}},
                      {"prefix": preview[2], "known": {a.me: [61, sm.digest(rows[0])]}},
                      {"prefix": preview[2], "known": {a.me: [True, sm.digest(rows[0])]}}):
            full = await a.receive(c.me, "page", dict(position=pos, **extra))
            self.assertEqual(full, a.journal.page(pos))
        result = await a.receive(c.me, "page", dict(position=pos, prefix=preview[2],
                                                    known=c.checkpoints.known(preview[0])))
        compact = result["rows"][0]
        with self.assertRaises(Conflict):
            c.checkpoints.expand(compact)  # accept/commit cannot borrow a partial prefix
        for bad in [[], rows[-1:], rows, "invalid", rows[61:][::-1]]:
            damaged = deepcopy(compact)
            damaged["value"]["data"]["tail"] = bad
            with self.assertRaises(sm.INVALID):
                c.journal.learn(c.checkpoints.expand(damaged, requested=preview))
            self.assertEqual(c.journal.position(), pos)
            self.assertEqual(c.journal.events.sorted, rows[:61])
        self.assertFalse(c.journal.pending())

    async def test_one_higher_offer_repairs_while_a_sibling_remains_stalled(self):
        a, b, c, _ = await self.partial()
        waiting, release = asyncio.Event(), asyncio.Event()
        original = c.call
        reads = []

        async def hold(who, method, value, **kw):
            if who == b.me and method == "offer":
                waiting.set()
                await release.wait()
            if method == "page":
                reads.append(who)
            return await original(who, method, value, **kw)

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(c, "call", hold):
            run = asyncio.create_task(c.sync(background=True))
            try:
                async with asyncio.timeout(2):
                    await waiting.wait()
                    while c.journal.position() != a.journal.position():
                        await asyncio.sleep(.01)
                    self.assertFalse(run.done())
            finally:
                release.set()
                await run
        self.assertEqual(reads, [a.me])
        self.check_replay((a, b, c))

    async def test_empty_local_tail_accepts_compressed_full_page_and_old_sender(self):
        a, b, c, _ = await self.partial(0)
        request = dict(position=c.journal.position(), pageEncoding="zlib")
        result = await a.receive(c.me, "page", request)
        self.assertEqual(set(result), {"zlib"})
        expected = a.journal.page(c.journal.position())
        self.assertEqual(store.unpack_page(result), expected)
        original = a.receive

        async def legacy(who, method, body):
            if method == "page":
                return expected
            return await original(who, method, body)

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(a, "receive", legacy):
            await c.catch_up(a.me, a.journal.position())
        self.check_replay((a, b, c))

    async def test_reboot_between_two_large_checkpoints_requests_only_the_second(self):
        a, b, c, _ = await self.partial()
        start, first = c.journal.position(), a.journal.position()
        _, rows = make_events(a, 66, key=2, pad=915)
        b.journal.events.ingest(rows, witness=a.me)
        source = a.call

        async def skip(who, *args, **kwargs):
            if who != c.me:
                return await source(who, *args, **kwargs)

        with patch.object(a, "call", skip):
            await a.checkpoint()
        self.assertEqual(len(a.journal.page(start)["rows"]), 2)
        latest = a.journal.position()
        self.assertEqual(latest[0], first[0] + 1)
        requested = []
        original = c.call

        async def drop_second(who, method, body, **kwargs):
            requested.append(body["position"])
            if body["position"] == first:
                return
            return await original(who, method, body, **kwargs)

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(c, "call", drop_second):
            await c.catch_up(a.me, latest, background=True)
        self.assertEqual(requested, [start, first])
        self.assertEqual(c.journal.position(), first)
        c.disconnect()
        c = membership.reboot(self, "c").center
        self.assertEqual(c.journal.position(), first)
        await self.poll("abc")
        with patch.object(c.room, "overlay_read", return_value=True), patch.object(c, "call", wraps=c.call) as read:
            await c.catch_up(b.me, latest, background=True)
            read.assert_awaited_once()
            self.assertEqual(read.await_args.args[2]["position"], first)
        self.check_replay((a, b, c))

    async def test_authenticated_warm_gap_repairs_without_granting_a_vote(self):
        a, b, c, _ = await self.partial()
        pk = c.peer(a.me)
        c.last_majority = 0
        with patch.object(c.room, "overlay_read", return_value=True):
            await c.overlay_probe(pk, c.room.visible[pk], c.room.links[pk], True)
            await asyncio.wait_for(c.running["LogRepair"], 2)
        self.assertFalse(c.can_edit() or c.last_majority)
        self.check_replay((a, b, c))
        await c.barrier()
        self.assertTrue(c.can_edit())

    async def test_recovery_probe_cannot_vote_for_a_later_position_but_can_start_a_page_read(self):
        a, b, c, _ = await self.partial()
        c.last_majority = 0
        with patch.object(c.room, "overlay_read", return_value=True):
            with self.assertRaises(Unavailable):
                await c._verify_majority(recovery=True)
            await asyncio.wait_for(c.running["LogRepair"], 2)
        self.assertFalse(c.can_edit() or c.last_majority)
        self.check_replay((a, b, c))

    async def test_failed_first_source_does_not_discard_second_live_source(self):
        a, b, c, _ = await self.partial()
        started, release = asyncio.Event(), asyncio.Event()
        reads = []
        original = c.call

        async def fail_first(who, method, *args, **kwargs):
            if method == "page":
                reads.append(who)
                if who == a.me:
                    started.set()
                    await release.wait()
                    return
            return await original(who, method, *args, **kwargs)

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(c, "call", fail_first):
            c.start_log_repair(c.channel, [(a.me, a.journal.position())])
            await asyncio.wait_for(started.wait(), 2)
            pending = c.running["LogRepair"]
            c.start_log_repair(c.channel, [(a.me, a.journal.position()), (b.me, b.journal.position())])
            self.assertIs(pending, c.running["LogRepair"])
            release.set()
            await asyncio.wait_for(pending, 2)
        self.assertEqual(reads, [a.me, b.me])
        self.check_replay((a, b, c))

    async def test_data_page_encoding_is_negotiated_again_for_every_survey(self):
        a, b, c = await self.start()
        old = a.receive
        requests = []
        support = True

        async def observe(who, method, body):
            result = await old(who, method, body)
            if method == "offer" and not support:
                result.pop("pageEncoding", None)
            if method == "data-page":
                requests.append((body, "zlib" in result))
            return result

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(a, "receive", observe):
            for key, support in enumerate((True, False, True), 1):
                before = c.journal.events.frontier()
                _, rows = make_events(a, 12, key=key, pad=850)
                await c.sync()
                self.assertEqual(len(requests), key)
                expected = dict(frontier=before, pageEncoding="zlib") if support else before
                self.assertEqual(requests[-1], (expected, support))
                self.assertEqual(c.journal.events.digest(), a.journal.events.digest())
                b.journal.events.ingest(rows, witness=a.me)
        self.check_replay((a, b, c))

    def test_compressed_replies_are_bounded_and_single_frame(self):
        self.assertEqual(store.pack_page({"pages": []}), {"pages": []})
        raw = zlib.compress(b'{"pages":[]}')
        for value in (raw[:-1], raw + raw, raw + b"x", zlib.compress(b"{}" + b" " * store.MAX_MESSAGE),
                      zlib.compress(b"[]"), zlib.compress(b'{"zlib":""}'), b"invalid"):
            with self.assertRaises(ValueError):
                store.unpack_page({"zlib": store.encode(value)})
        for value in ({"zlib": 0}, {"zlib": "!"}, {"zlib": store.encode(raw), "rows": []}):
            with self.assertRaises(ValueError):
                store.unpack_page(value)

    def clock(self):
        clock = self.enterContext(patch.object(checkpoint, "time"))
        clock.monotonic.return_value = time.monotonic() + checkpoint.STARTUP + 1
        self.clock_value = clock.monotonic

    def advance(self, seconds=checkpoint.SETTLE+1):
        self.clock_value.return_value += seconds

    async def cycle(self, c):
        await c.sync(background=True)
        if task := c.running.get("Checkpoint"):
            await asyncio.wait_for(task, 4)

    async def due(self, c):
        await self.cycle(c)
        self.advance()
        await self.cycle(c)

    def check_replay(self, clients):
        def fields(state):
            return dict(vars(state), directory=vars(state.directory))

        self.assertEqual(len({c.journal.events.digest() for c in clients}), 1)
        for c in clients:
            again = Journal(c.vault, c.channel.signer, c.log)
            self.assertEqual(again.position(), c.journal.position())
            self.assertEqual(again.events.digest(), c.journal.events.digest())
            self.assertEqual(fields(again.events.project()), fields(c.state))
            self.assertFalse(c.state.attempts)

    async def test_cap_one_page_relay_mixed_release_and_reboot(self):
        clients = await self.start("abcd")
        a, b, c = [s for s in clients if s.me in s.state.voters]
        d, = [s for s in clients if s.me not in s.state.voters]
        reboot_key = "abcd"[clients.index(d)]
        self.clock()
        initial = a.state.slot
        uid, rows = make_events(d, 257)
        for client in a, b, c:
            for i in range(0, len(rows), 128):
                client.journal.events.ingest(rows[i:i+128], witness=d.me)
        seen = []
        old = c.receive

        async def legacy(who, method, value):
            if method == "commit":
                seen.append(value["decision"]["value"]["data"])
            answer = await old(who, method, value)
            if method == "offer":
                answer.pop("checkpoint", None)
            return answer

        with patch.object(c, "receive", legacy):
            await a.sync()
            self.assertFalse(a.running)
            await self.due(a)
            self.assertEqual(a.state.slot, initial+1)
            self.assertEqual(a.checkpoints.stats["committed"], 1)
            self.assertEqual(a.checkpoints.stats["references"], 2)
            self.assertEqual(a.checkpoints.stats["acceptsByRef"], 1)
            self.assertEqual(b.checkpoints.stats["expanded"], 2)
            self.assertEqual(seen, [dict(pages=rows[:128])])
            self.assertEqual(a.checkpoints.diagnostics()["pending"], 129)
            self.assertEqual(len(list(a.vault.items("events"))), 129)
            self.assertEqual(a.state.records[uid]["revision"], 257)
            await self.cycle(a)
            self.assertEqual(a.state.slot, initial+1)
            self.check_replay((a, b, c, d))
            self.advance()
            await self.cycle(a)
            self.assertEqual(a.state.slot, initial+2)
            self.assertEqual(a.checkpoints.diagnostics()["pending"], 1)
        await d.checkpoint()
        self.assertEqual(a.state.slot, initial+3)
        d.disconnect()
        d = membership.reboot(self, reboot_key).center
        self.check_replay((a, b, c, d))
        self.assertEqual(d.checkpoints.diagnostics()["pinned"], 257)
        for i in range(0, len(rows), 128):
            d.journal.events.ingest(rows[i:i+128], witness=a.me)
        self.assertEqual(d.journal.events.sorted, [])
        self.assertEqual(d.state.records[uid]["revision"], 257)

    async def test_age_byte_triggers_and_no_idle_churn(self):
        a, b = await self.start("ab")
        self.clock()
        initial = a.state.slot
        make_events(a, 1)
        await self.due(a)
        self.assertEqual(a.state.slot, initial)
        self.advance(checkpoint.TAIL_AGE)
        await self.cycle(a)
        self.assertEqual(a.state.slot, initial+1)
        self.advance(checkpoint.TAIL_AGE)
        await self.cycle(a)
        self.assertEqual(a.state.slot, initial+1)
        make_events(a, 2, pad=checkpoint.PAGE_BYTES)
        await self.due(a)
        self.assertEqual(a.state.slot, initial+2)
        self.assertEqual(a.checkpoints.diagnostics()["pending"], 1)
        self.advance()
        await self.cycle(a)
        self.assertEqual(a.state.slot, initial+3)
        self.check_replay((a, b))

    async def test_minority_cannot_pin_then_survivors_take_over(self):
        a, b, c = await self.start()
        self.clock()
        initial, voters = a.state.slot, a.state.voters.copy()
        _, rows = make_events(a, 128)
        for peer in b, c:
            peer.journal.events.ingest(rows, witness=a.me)
        await self.cycle(a)
        self.wire("a", "a")
        for key in "bc":
            self.wire(key, "bc")
        await self.poll("abc")
        await self.due(a)
        self.assertFalse(a.journal.pending())
        self.assertEqual(a.checkpoints.stats["rounds"], 0)
        with self.assertRaises(Conflict):
            await a.barrier()
        await self.due(b)
        self.assertEqual(a.state.slot, initial)
        self.assertEqual(b.state.slot, initial+1)
        self.assertEqual(c.state.slot, initial+1)
        for key in "abc":
            self.wire(key, "abc")
        await self.poll("abc")
        await self.converge()
        self.check_replay((a, b, c))
        self.assertEqual(a.state.voters, voters)

    async def test_foreground_busy_dispatch_pause_and_slow_majority(self):
        a, b, c = await self.start()
        self.clock()
        make_events(a, 128)
        await self.cycle(a)
        self.advance()
        with a.checkpoints.busy():
            await self.cycle(a)
        self.advance()
        with patch.object(a.reprints, "dispatching", {"pending"}):
            await self.cycle(a)
        with patch.object(type(a.room), "paused", True):
            await self.cycle(a)
        async with a.journal.lock:
            await self.cycle(a)
        async with a.content.verifying:
            await self.cycle(a)
        with patch.object(checkpoint, "FAST", 0):
            await self.cycle(a)
        self.assertEqual(a.checkpoints.stats["rounds"], 0)
        await self.due(a)
        self.assertEqual(a.checkpoints.stats["committed"], 1)

    async def test_foreground_arriving_during_prepare_yields_without_accept(self):
        a, b, c = await self.start()
        self.clock()
        make_events(a, 128)
        old = a.call
        methods = []

        async def interrupt(who, method, value, **kwargs):
            if method in ("prepare", "accept", "commit"):
                self.assertEqual(kwargs["traffic"], mesh_http.MAINTENANCE)
                methods.append(method)
                a.checkpoints.defer()
            return await old(who, method, value, **kwargs)

        with patch.object(a, "call", interrupt):
            await self.due(a)
        self.assertTrue(methods)
        self.assertEqual(set(methods), {"prepare"})
        self.assertFalse(any(s.journal.pending() for s in (a, b, c)))
        await a.checkpoint()
        self.check_replay((a, b, c))

    async def test_accepted_without_majority_recovers_only_after_real_votes(self):
        a, b, c = await self.start()
        self.clock()
        initial = a.state.slot
        make_events(a, 128)
        orig = a.call

        async def lose(who, method, *args, **kw):
            if method != "accept":
                return await orig(who, method, *args, **kw)

        with patch.object(a, "call", lose):
            await self.due(a)
        self.assertEqual(a.state.slot, initial)
        self.assertTrue(a.journal.pending())
        self.assertEqual(len(a.journal.events.sorted), 128)
        self.assertEqual(a.checkpoints.stats["rounds"], 1)
        a.disconnect()
        a = membership.reboot(self, "a").center
        self.assertTrue(a.journal.pending())
        self.assertFalse(a.can_edit())
        self.wire("a", "a")
        with self.assertRaises(Conflict):
            await a.sync()
        self.assertTrue(a.journal.pending())
        self.assertEqual(a.state.slot, initial)
        self.wire("a", "abc")
        await self.poll("abc")
        await self.converge()
        self.assertFalse(a.journal.pending())
        self.assertEqual(a.state.slot, initial+1)
        self.check_replay((a, b, c))

    async def test_stalled_commit_does_not_own_lock_and_lost_broadcast_repairs(self):
        a, b, c = await self.start()
        self.clock()
        make_events(a, 128)
        initial = a.state.slot
        send, stalled, release = a.call, asyncio.Event(), asyncio.Event()

        async def drop(who, method, *args, **kw):
            if method == "commit":
                stalled.set()
                await release.wait()
                return None
            return await send(who, method, *args, **kw)

        await self.cycle(a)
        self.advance()
        with patch.object(a, "call", drop):
            await a.sync(background=True)
            task = a.running["Checkpoint"]
            try:
                await asyncio.wait_for(stalled.wait(), 3)
                self.assertEqual(a.state.slot, initial+1)
                self.assertFalse(a.journal.lock.locked())
                self.assertEqual(b.state.slot, initial)
                self.assertEqual(c.state.slot, initial)
                await asyncio.wait_for(a.checkpoint(), 1)
            finally:
                release.set()
                await task
        a.disconnect()
        a = membership.reboot(self, "a").center
        await self.poll("abc")
        await self.converge()
        self.assertEqual(a.state.slot, initial+1)
        self.check_replay((a, b, c))

    async def test_bad_reference_or_bad_vote_cannot_remove_a_row(self):
        a, b, c = await self.start()
        self.clock()
        _, rows = make_events(a, 128)
        c.journal.events.ingest(rows, witness=a.me)
        initial = c.journal.position()
        original, messages = a.call, []

        async def drop(who, method, value, **kw):
            if method == "commit" and who == c.me:
                messages.append(value)
                return None
            return await original(who, method, value, **kw)

        with patch.object(a, "call", drop):
            await self.due(a)
        message, = messages
        for change in ("ref", "proof"):
            bad = deepcopy(message)
            if change == "ref":
                bad["decision"]["value"]["data"] = dict(pageRef="0"*64)
            else:
                bad["decision"]["votes"] = []
            with self.assertRaises(Conflict):
                await c.receive(a.me, "commit", bad)
            self.assertEqual(c.journal.position(), initial)
            self.assertEqual(len(list(c.vault.items("events"))), 128)
        await c.receive(a.me, "commit", message)
        await c.receive(a.me, "commit", message)
        self.check_replay((a, b, c))

    async def test_real_foreground_preempts_stuck_prepare_without_waiting_for_timeout(self):
        a, b, c = await self.start()
        self.clock()
        make_events(a, 128)
        await self.cycle(a)
        self.advance()
        entered, cancelled = asyncio.Event(), asyncio.Event()
        call = a.call

        async def block(who, purpose, value, **kwargs):
            if purpose == "prepare" and kwargs.get("traffic") == mesh_http.MAINTENANCE:
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return await call(who, purpose, value, **kwargs)

        initial = a.state.slot
        with patch.object(a, "call", block):
            await a.sync(background=True)
            worker = a.running["Checkpoint"]
            try:
                await asyncio.wait_for(entered.wait(), 1)
                await asyncio.wait_for(a.checkpoint(), 1)
                await asyncio.wait_for(worker, 1)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        self.assertTrue(cancelled.is_set())
        self.assertFalse(a.checkpoints.preparing)
        self.assertEqual(a.checkpoints.stats["committed"], 0)
        self.assertEqual(a.state.slot, initial+1)
        self.check_replay((a, b, c))

    async def test_edit_after_accept_rechecks_the_prefix_and_preserves_newer_events(self):
        a, b, c = await self.start()
        self.clock()
        uid, _ = make_events(a, 128)
        await self.cycle(a)
        self.advance()
        entered, release = asyncio.Event(), asyncio.Event()
        call = a.call

        async def pause(who, purpose, value, **kwargs):
            if purpose == "accept" and kwargs.get("traffic") == mesh_http.MAINTENANCE:
                entered.set()
                await release.wait()
            return await call(who, purpose, value, **kwargs)

        initial = a.state.slot
        with patch.object(a, "call", pause):
            await a.sync(background=True)
            worker = a.running["Checkpoint"]
            try:
                await asyncio.wait_for(entered.wait(), 2)
                edit = asyncio.create_task(a.checkpoint())
                await asyncio.sleep(0)
                self.assertFalse(edit.done())
                make_events(a, 1)
                release.set()
                await asyncio.wait_for(asyncio.gather(worker, edit), 3)
            finally:
                release.set()
                await worker
        self.assertEqual(a.state.slot, initial+1)
        self.assertEqual(a.state.records[uid]["revision"], 129)
        self.assertEqual(len(a.journal.events.sorted), 1)
        await a.checkpoint()
        self.assertEqual(a.state.slot, initial+2)
        self.check_replay((a, b, c))

    async def test_partial_sqlite_delete_rolls_back_original_events_and_position(self):
        a, b, c = await self.start()
        _, rows = make_events(a, 4)
        c.journal.events.ingest(rows, witness=a.me)
        start = c.journal.position()
        drop = c.vault.drop
        interrupted = []

        def fault(scope, *args):
            drop(scope, *args)
            if scope == "events":
                interrupted.append(scope)
                if len(interrupted) == 2:
                    raise OSError("simulated I/O failure")

        with patch.object(c.vault, "drop", fault):
            await a.checkpoint()
        self.assertEqual(len(interrupted), 2)
        self.assertEqual(c.journal.position(), start)
        self.assertEqual(list(d for _, d in c.vault.items("events")), rows)
        c.disconnect()
        c = membership.reboot(self, "c").center
        self.assertEqual(c.journal.position(), start)
        self.assertEqual(c.journal.events.sorted, rows)
        await self.poll("abc")
        await self.converge()
        self.check_replay((a, b, c))

    async def test_one_slow_control_pull_never_blocks_surveys_or_ingests_after_pause(self):
        a, b, c = await self.start()
        _, rows = make_events(a, 6)
        c.journal.events.ingest(rows, witness=a.me)
        initial = c.journal.position()
        orig = a.call

        async def skip(who, method, *args, **kwargs):
            if who != c.me:
                return await orig(who, method, *args, **kwargs)

        with patch.object(a, "call", skip):
            await a.checkpoint()
        self.assertEqual(c.journal.position(), initial)
        entered, release = asyncio.Event(), asyncio.Event()
        pages, offers = [], []
        call = c.call

        async def delay(who, method, value, **kwargs):
            answer = await call(who, method, value, **kwargs)
            if method == "offer":
                offers.append(who)
            if method == "page":
                self.assertEqual(kwargs["timeout"], mesh_http.PAGE_DEADLINE)
                self.assertEqual(answer["rows"][0]["value"]["data"], dict(pageRef=value["prefix"]))
                pages.append(who)
                entered.set()
                await release.wait()
            return answer

        with patch.object(c.room, "overlay_read", return_value=True), patch.object(c, "call", delay):
            await c.sync(background=True)
            worker = c.running["LogRepair"]
            try:
                await asyncio.wait_for(entered.wait(), 1)
                await asyncio.wait_for(c.sync(background=True), 1)
                self.assertEqual(len(offers), 4)
                self.assertIs(c.running["LogRepair"], worker)
                self.assertEqual(len(pages), 1)
                with patch.object(type(c.room), "paused", True):
                    release.set()
                    await worker
                self.assertEqual(c.journal.position(), initial)
                self.assertEqual(c.journal.events.sorted, rows)
                await c.sync(background=True)
                await c.running["LogRepair"]
            finally:
                release.set()
                await worker
        self.assertEqual(c.checkpoints.stats["expanded"], 1)
        self.check_replay((a, b, c))

    async def test_mismatched_large_page_on_slow_link_waits_for_data(self):
        a, b = await self.start("ab")
        self.clock()
        _, rows = make_events(a, 128)
        with patch.object(a.room, "overlay_read", return_value=True):
            await self.due(a)
            self.assertEqual(a.checkpoints.stats["rounds"], 0)
            b.journal.events.ingest(rows, witness=a.me)
            await self.due(a)
        self.assertEqual(a.checkpoints.stats["acceptsByRef"], 1)
        self.check_replay((a, b))

    async def test_late_interleaved_author_falls_back_to_replay(self):
        a, b, c = await self.start()
        _, other = make_events(c, 2, key=2)
        _, pages = make_events(a, 3)
        c.journal.events.ingest(pages, witness=a.me)
        self.assertNotEqual(c.journal.events.sorted[:3], pages)
        await a.checkpoint()
        self.assertEqual(c.journal.events.sorted, other)
        await c.checkpoint()
        self.check_replay((a, b, c))

    async def test_barrier_crossing_pin_discards_the_old_probe_and_asks_again(self):
        a, b = await self.start("ab")
        self.clock()
        _, rows = make_events(a, 128)
        b.journal.events.ingest(rows, witness=a.me)
        await self.cycle(a)
        self.advance()
        entered, release = asyncio.Event(), asyncio.Event()
        probes, send = [], a.call

        async def stalled(who, purpose, value, **kw):
            reply = await send(who, purpose, value, **kw)
            if purpose == "accept":
                entered.set()
                await release.wait()
            if purpose == "probe" and who == b.me:
                probes.append(reply)
                release.set()
            return reply

        with patch.object(a, "call", stalled):
            await a.sync(background=True)
            worker = a.running["Checkpoint"]
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertTrue(a.journal.pending() and b.journal.pending())
                verified = await a.barrier()
                self.assertEqual(verified.head, b.state.head)
            finally:
                release.set()
                await worker
        self.assertEqual(len(probes), 2)
        self.assertIsNone(probes[0])
        self.assertEqual(probes[1]["position"], a.journal.position())
        self.check_replay((a, b))

    async def test_barrier_never_reuses_an_old_probe_across_membership_change(self):
        a, b = await self.start("ab")
        real, probes = a.call, []

        async def rotate(who, method, body, **kwargs):
            reply = await real(who, method, body, **kwargs)
            if method == "probe":
                probes.append(reply)
                await b.submit("council", dict(voters=b.state.voters, automatic=False))
            return reply

        with patch.object(a, "call", rotate):
            with self.assertRaises(Conflict):
                await a.barrier()
        self.assertEqual(len(probes), 1)
        self.assertFalse(a.state.automatic)
