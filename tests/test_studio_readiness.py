"""An edit hint belongs to one signed round. It is never a voting credential."""
import asyncio
import time
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

import studio_recovery
from studio_consensus import Unavailable
from test_studio_center import Lab


class Readiness(Lab):
    async def test_local_hint_is_scoped_read_only_and_cannot_stand_in_for_a_barrier(self):
        a, b, c = await self.start()
        await a.barrier()
        position = a.journal.position()
        path = "/manage/studio/readiness"
        async with self.hosts["a"].browser() as browser:
            denied = await browser.get(self.hosts["b"].base + path)
            self.assertIn(denied.status_code, (403, 404))
            health = (await browser.get("/manage/studio/health")).json()
            board = (await browser.get("/manage/studio/tasks")).json()
            with patch.object(a, "call", AsyncMock(return_value=None)) as call:
                response = await browser.get(path)
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result, {k: health[k] for k in
                                 ("ready", "readinessKey", "revision", "quorumObserved", "localWrites")})
                self.assertEqual(result["readinessKey"], board["readinessKey"])
                self.assertEqual(result["revision"], board["revision"])
                self.assertTrue(result["quorumObserved"])
                call.assert_not_awaited()
                with self.assertRaises(Unavailable):
                    await a.barrier()
                self.assertTrue(call.await_count)
                self.assertFalse((await browser.get(path)).json()["quorumObserved"])
            self.assertEqual(a.journal.position(), position)
            await a.barrier()
            self.assertTrue((await browser.get(path)).json()["quorumObserved"])
            with patch.object(a, "ready", return_value=False):
                self.assertEqual((await browser.get(path)).json(), {"ready": False})

    async def test_sealed_position_in_first_status_can_only_refresh_an_advisory_hint(self):
        a, b, _ = await self.start()
        a.last_majority = 0
        link = self.a.links["b"]
        stamp = "fresh-overview-challenge"
        position = a.journal.position()
        survey = a.opening_survey("b")
        self.assertIsNotNone(survey)
        sealed = b.overview_reply("a", stamp)
        self.assertTrue(sealed and len(sealed) <= 2048)
        for bad in ("", "not base64!", "X" * 2049, sealed[2:]):
            a.observe_opening(survey, "b", link, stamp, bad)
            self.assertFalse(a.can_edit())
        a.observe_opening(survey, "b", link, "different", sealed)
        self.assertFalse(a.can_edit())
        a.observe_opening(survey, "b", link, stamp, sealed)
        self.assertTrue(a.can_edit())
        self.assertIsNone(a.opening_survey("b"))
        self.assertEqual(a.journal.position(), position)
        with patch.object(a, "call", AsyncMock(return_value=None)) as probe:
            with self.assertRaises(Unavailable):
                await a.barrier()
            self.assertTrue(probe.await_count)
        self.assertFalse(a.can_edit())
        a.observe_opening(a.opening_survey("b"), "b", link, stamp, sealed)
        self.assertFalse(a.can_edit())

    async def test_position_cannot_outlive_the_opening_route_or_override_a_more_recent_failure(self):
        a, b, _ = await self.start()
        a.last_majority = 0
        link = self.a.links["b"]
        for reason in ("denied", "link", "network", "cut", "failed", "pending", "changed", "late"):
            with self.subTest(reason=reason):
                survey = a.opening_survey("b")
                sealed = b.overview_reply("a", reason)
                self.assertIsNotNone(survey)
                self.assertIsNotNone(sealed)
                with ExitStack() as stack:
                    if reason == "denied":
                        stack.enter_context(patch.dict(link, snapshotDenied=True))
                    elif reason == "link":
                        stack.enter_context(patch.dict(self.a.links, b=link.copy()))
                    elif reason == "network":
                        self.a.network_generation += 1
                    elif reason == "cut":
                        stack.enter_context(patch.object(self.a, "connected", return_value=False))
                    elif reason == "failed":
                        a.recovery.failed(b.me, time.monotonic())
                    elif reason == "pending":
                        stack.enter_context(patch.object(a.journal, "pending", return_value=True))
                    elif reason == "changed":
                        stack.enter_context(patch.object(a.journal, "position", return_value=[0, "0"*64]))
                    elif reason == "late":
                        survey[0].started -= 16
                    a.observe_opening(survey, "b", link, reason, sealed)
                    self.assertFalse(a.can_edit())
                self.assertFalse(a.can_edit())
        with patch.object(b.journal, "pending", return_value=True):
            self.assertIsNone(b.overview_reply("a", "pending"))
        with patch.dict(self.b.links["a"], snapshotDenied=True):
            self.assertIsNone(b.overview_reply("a", "denied"))

    async def test_new_connection_cannot_replace_a_failed_signer_or_revive_an_old_round(self):
        a, b, c = await self.start()
        a.last_majority = 0
        position = a.journal.position()
        survey = studio_recovery.Survey(a)
        link = a.room.links[a.peer(b.me)]
        survey.observe(b.me, position, link)
        self.assertTrue(a.can_edit())
        a.recovery.failed(b.me, time.monotonic())
        self.assertFalse(a.can_edit())
        self.assertTrue(a.recovery.reachable())  # C is live but did not reply.
        a.recovery.notify()
        survey.observe(b.me, position, link)
        self.assertFalse(a.can_edit())
        self.assertTrue(a.recovery.needed())
        await a.barrier()
        self.assertTrue(a.can_edit())
        newer = a.last_majority
        a.recovery.failed(b.me, survey.started)
        a.recovery.timeout(survey.started)
        self.assertEqual(a.last_majority, newer)
        self.assertTrue(a.can_edit())
        a.room.network_generation += 1
        self.assertFalse(a.can_edit())

    async def test_silent_overlay_only_expires_the_matching_first_hop(self):
        from mesh_feed import Cadence
        a, b, c = await self.start()
        key = a.peer(b.me)
        clock = a.room.overlay_cadences[key] = Cadence()
        now = time.monotonic()
        gap = clock.observe(now)
        self.assertTrue(a.recovery.confirm(now, {a.me, b.me}))
        self.assertTrue(a.can_edit())
        with patch("studio_recovery.time.monotonic", return_value=now + gap + .02):
            self.assertFalse(a.can_edit())
            self.assertTrue(a.recovery.needed())
            clock.observe(now + gap + .01)
            self.assertFalse(a.can_edit())
        # The same stale path cannot veto two current voters, and a
        # replacement monitor cannot inherit the previous one's activity.
        newer = now + gap + .03
        with patch("studio_recovery.time.monotonic", return_value=newer):
            self.assertTrue(a.recovery.confirm(newer, {a.me, b.me, c.me}))
            a.room.overlay_cadences[key] = Cadence()
            self.assertTrue(a.can_edit())
            a.recovery.interrupted(a.peer(c.me))
            self.assertFalse(a.can_edit())
            self.assertTrue(a.recovery.confirm(newer + .01, {a.me, b.me}))
            self.assertTrue(a.can_edit())

    async def test_losing_one_of_three_matching_witnesses_does_not_flicker(self):
        a, b, c = await self.start()
        survey = studio_recovery.Survey(a)
        for peer in (b, c):
            survey.observe(peer.me, a.journal.position(), a.room.links[a.peer(peer.me)])
        self.assertEqual(a.last_majority, survey.started)
        a.recovery.interrupted(a.peer(c.me))
        self.assertTrue(a.can_edit())
        a.recovery.interrupted(a.peer(b.me))
        self.assertFalse(a.can_edit())
        self.assertEqual(a.last_majority, survey.started)
        self.assertTrue(a.recovery.returning(a.peer(b.me)))
        await a.barrier()
        self.assertTrue(a.can_edit())

    async def test_quick_retries_end_on_a_different_quorum_and_cannot_be_extended_by_failure(self):
        a, b, c = await self.start()
        recovery = a.recovery
        pk = a.peer(b.me)
        self.assertTrue(recovery.confirm(time.monotonic(), {a.me, b.me}))
        recovery.interrupted(pk)
        self.assertTrue(recovery.returning(pk))
        self.assertFalse(recovery.returning(a.peer(c.me), window=60))
        # Age just the outage. Voter C is still sending fresh heartbeats.
        recovery.lost_at -= 35
        recovery.interrupted(pk)
        self.assertFalse(recovery.returning(pk))
        self.assertTrue(recovery.returning(pk, window=60))
        self.assertTrue(recovery.confirm(time.monotonic(), {a.me, c.me}))
        self.assertFalse(recovery.returning(pk, window=60))
        recovery.interrupted(a.peer(c.me))
        self.assertTrue(recovery.returning(a.peer(c.me), window=60))
        recovery.lost_at -= 61
        self.assertFalse(recovery.returning(a.peer(c.me), window=60))

    async def test_nonvoter_must_replace_a_lost_witness_in_a_new_round(self):
        peers = await self.start("abcd")
        client, = [p for p in peers if p.me not in p.state.voters]
        a, b, c = client.state.voters
        sent = time.monotonic()
        self.assertTrue(client.recovery.confirm(sent, {a, b}))
        self.assertTrue(client.can_edit())
        pk = client.peer(b)
        client.room.links[pk] = dict(client.room.links[pk])
        self.assertFalse(client.can_edit())
        self.assertFalse(client.recovery.confirm(time.monotonic(), {c, client.me}))
        self.assertFalse(client.can_edit())
        self.assertTrue(client.recovery.confirm(time.monotonic(), {a, c}))
        self.assertTrue(client.can_edit())
        with patch.object(client.state, "epoch", client.state.epoch + 1):
            self.assertFalse(client.can_edit())
        with patch.object(client, "channel", None):
            self.assertFalse(client.recovery.confirmed())
        client.recovery.reset()
        self.assertFalse(client.can_edit())

    async def test_rejected_live_peer_does_not_leave_worker_waiting_for_offline_peer(self):
        a, b, c = await self.start()
        a.last_majority = 0
        target = self.a.replica_target

        def missing(key):
            return None if key == a.peer(c.me) else target(key)

        async def rejected(who, *args, **kwargs):
            self.assertEqual(who, b.me)
            await asyncio.sleep(.01)

        with patch.object(self.a, "replica_target", missing), patch.object(a, "call", rejected):
            with self.assertRaises(Unavailable):
                await asyncio.wait_for(a._verify_majority(recovery=True), .7)
        self.assertFalse(a.can_edit())
        await a._verify_majority(recovery=True)
        self.assertTrue(a.can_edit())

    async def test_replayed_proposal_does_not_refresh_a_lost_quorum(self):
        a, b, c = await self.start()
        action = dict(voters=a.state.voters, automatic=False)
        op = "5e" * 16
        outcome = await a.submit("council", action, op=op)
        await a.barrier()
        a.recovery.timeout(time.monotonic())
        self.assertFalse(a.can_edit())
        last = a.last_majority
        with patch.object(a, "call", AsyncMock(side_effect=AssertionError("replayed command"))):
            self.assertEqual(await a.submit("council", action, op=op), outcome)
        self.assertEqual(last, a.last_majority)
        self.assertFalse(a.can_edit())

    async def test_slow_handover_never_cancels_or_duplicates_the_background_read(self):
        a, b, c = await self.start()
        a.recovery.reset()
        reached, allow = asyncio.Event(), asyncio.Event()
        requests = []
        send = a.call

        async def stall(who, method, body, *args, **kwargs):
            self.assertEqual(method, "probe")
            self.assertNotIn(who, requests)
            requests.append(who)
            reached.set()
            await allow.wait()
            return await send(who, method, body, *args, **kwargs)

        with patch.object(a, "call", stall):
            worker = asyncio.create_task(a.recovery.verify())
            try:
                await asyncio.wait_for(reached.wait(), 1)
                await asyncio.wait_for(a.recovery.check_electorate(), 1)
                self.assertFalse(worker.done() or a.can_edit())
                self.assertEqual(set(requests), {b.me, c.me})
            finally:
                allow.set()
                await worker
        self.assertTrue(a.can_edit())
        self.assertIsNone(a.recovery.checking)

    async def test_unsuccessful_proposal_revokes_only_the_hint(self):
        a, _, _ = await self.start()
        await a.barrier()
        self.assertTrue(a.can_edit())
        position = a.journal.position()
        with patch.object(a.journal, "propose", AsyncMock(side_effect=Unavailable)):
            with self.assertRaises(Unavailable):
                await a.submit("council", dict(voters=a.state.voters, automatic=False))
        self.assertFalse(a.can_edit())
        self.assertEqual(a.journal.position(), position)

    async def test_no_duplicate_after_denial_or_route_epoch_change(self):
        from fastapi import HTTPException
        from unittest.mock import Mock
        a, b, _ = await self.start()
        plan = Mock(delay=.01, responded=False)
        with patch.object(self.a, "probe_plan", return_value=plan):
            for status in (401, 403):
                with patch.object(self.a, "file_request", AsyncMock(side_effect=HTTPException(status))) as send:
                    self.assertIsNone(await a.call(b.me, "probe", {}))
                    send.assert_awaited_once()
            plan.spare.assert_not_called()

            async def obsolete(*args, **kwargs):
                self.a.network_generation += 1
                await asyncio.sleep(.035)
                raise HTTPException(502)

            with patch.object(self.a, "file_request", AsyncMock(side_effect=obsolete)) as send:
                self.assertIsNone(await a.call(b.me, "probe", {}))
                send.assert_awaited_once()
            plan.spare.assert_not_called()

    async def test_never_plan_duplicate_write_or_vote(self):
        from fastapi import HTTPException
        a, b, _ = await self.start()
        with patch.object(self.a, "probe_plan", side_effect=AssertionError("not a probe")):
            for method in ("prepare", "accept", "commit", "data-push"):
                with patch.object(self.a, "file_request", AsyncMock(side_effect=HTTPException(503))) as send:
                    self.assertIsNone(await a.call(b.me, method, {}))
                    send.assert_awaited_once()
