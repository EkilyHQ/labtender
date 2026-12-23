"""Fault boundaries in the studio coordinator. Only synthetic devices."""
import asyncio
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from print_history import QueueConflict
from studio_plans import Conflict
from studio_store import Store
import test_membership as membership
from test_studio_tasks import TaskLab


class Crash(Exception):
    pass


class TestSafety(TaskLab):
    async def test_two_confirmed_starts_race_for_one_device_and_one_ambiguous_reply(self):
        a, b, observer = await self.cut()
        tickets = [(node, await self.prepare(node)) for node in (a, b)]
        ready, claimants = asyncio.Event(), set()

        def coordinated(node):
            submit = node.submit

            async def send(kind, data, **kwargs):
                if kind == "claim":
                    claimants.add(node.me)
                    if len(claimants) == 2:
                        ready.set()
                    await asyncio.wait_for(ready.wait(), 5)
                return await submit(kind, data, **kwargs)
            return send

        for node, _ in tickets:
            node.printers[0].client.publish.side_effect = OSError("reply lost")
            self.enterContext(patch.object(node, "submit", coordinated(node)))
        results = await asyncio.gather(*(n.reprints.start(**t) for n, t in tickets), return_exceptions=True)
        self.assertEqual(claimants, {a.me, b.me})
        winners = [n for (n, _), result in zip(tickets, results)
                   if isinstance(result, dict) and result.get("status") == "uncertain"]
        self.assertEqual(len(winners), 1, repr(results))
        self.assertEqual(sum(isinstance(r, (Conflict, QueueConflict, HTTPException)) for r in results), 1)
        await self.converge()
        for site in (a, b, observer):
            plan = site.state.plans[self.key]
            self.assertEqual(plan["active"]["owner"], winners[0].me)
            self.assertEqual(plan["active"]["state"], "uncertain")
            self.assertEqual([i["taskId"] for i in plan["items"]], self.order)
            self.assertEqual(len(site.state.attempts), 1)
        for node, ticket in tickets:
            with self.assertRaises((Conflict, QueueConflict, HTTPException)):
                await node.reprints.start(**ticket)
            self.assertEqual(node.printers[0].client.publish.call_count, int(node is winners[0]))

    async def test_next_edit_repairs_a_missing_certificate_before_the_next_heartbeat(self):
        a, b, c = await self.cut()
        before = a.state.slot
        with patch.object(a, "broadcast", return_value=None):
            await a.submit("domains", dict(revision=0, domains={k: "test" for k in a.state.joined}))
        self.assertEqual(b.state.slot, before)
        self.assertEqual(c.state.slot, before)
        self.assertFalse(a.tasks.board()["readOnly"])
        op = secrets.token_hex(16)
        reorder = dict(physical=self.key, revision=self.revision, action="reordered",
                       entries=self.entries[::-1])
        saved = await a.submit("queue", reorder, op=op)
        self.assertEqual(saved, await a.submit("queue", reorder, op=op))
        self.assertEqual(a.state.slot, before + 2)
        await self.converge()
        for site in (a, b, c):
            self.assertEqual(site.state.domain_revision, 1)
            self.assertEqual(site.state.plans[self.key]["revision"], self.revision + 1)
            self.assertEqual(site.journal.position(), a.journal.position())

    async def test_two_survivors_import_and_reorder_with_the_same_ballot_counter(self):
        a, b, _ = await self.cut()
        for k in "ab":
            self.wire(k, "ab")
        self.wire("c", "c")
        await self.poll("ab")
        low, high = sorted((a, b), key=lambda site: site.me)
        # Independent installers can generate the same numeric counter.
        # The signed ballots are still ordered by their distinct authors.
        low.journal.high = high.journal.high = max(a.journal.high, b.journal.high) + 10
        generation = secrets.token_hex(16)
        op = secrets.token_hex(16)

        def slow(call):
            async def exchange(peer, method, body, **kwargs):
                if peer in (a.me, b.me):
                    await asyncio.sleep(0.065)
                result = await call(peer, method, body, **kwargs)
                if peer in (a.me, b.me):
                    await asyncio.sleep(0.065)
                return result
            return exchange

        reorder = dict(physical=self.key, revision=self.revision, action="reordered",
                       entries=self.entries[::-1])
        seed = dict(generation=generation, entries={}, folders=[], hidden={}, pins=[])
        with patch.object(a, "call", slow(a.call)), patch.object(b, "call", slow(b.call)):
            results = await asyncio.gather(low.submit("queue", reorder, op=op),
                                           high.submit("seed", seed), return_exceptions=True)
        self.assertTrue(all(isinstance(row, dict) for row in results), repr(results))
        self.assertEqual(results[0], await low.submit("queue", reorder, op=op))
        self.assertEqual(a.journal.position(), b.journal.position())
        for node in (a, b):
            self.assertIn((high.me, generation), node.state.directory.seeds)
            plan = node.state.plans[self.key]
            self.assertEqual(plan["revision"], self.revision + 1)
            self.assertEqual([row["taskId"] for row in plan["items"]], self.order[::-1])

    async def test_proactive_repair_needs_matching_parent_and_an_acknowledged_position(self):
        a, b, _ = await self.cut()
        for k in "ab":
            self.wire(k, "ab")
        self.wire("c", "c")
        await self.poll("ab")
        parent = b.journal.position()
        with patch.object(a, "broadcast", return_value=None):
            await a.submit("domains", dict(revision=0, domains={k: "test" for k in a.state.joined}))
        a.last_majority = 0
        send = a.call
        commits = []

        async def mismatched(peer, purpose, value, **kwargs):
            if purpose == "commit":
                commits.append(value)
            res = await send(peer, purpose, value, **kwargs)
            if res and purpose == "offer":
                res["position"] = [parent[0], "0" * 64]
            return res

        with patch.object(a, "call", mismatched):
            await a.sync()
        self.assertFalse(commits)
        self.assertTrue(a.tasks.board()["readOnly"])
        self.assertEqual(b.journal.position(), parent)

        async def lost_ack(peer, purpose, value, **kwargs):
            res = await send(peer, purpose, value, **kwargs)
            if purpose == "commit":
                commits.append(value)
                return None
            return res

        with patch.object(a, "call", lost_ack):
            await a.sync()
        self.assertEqual(len(commits), 1)
        self.assertEqual(a.journal.position(), b.journal.position())
        self.assertTrue(a.tasks.board()["readOnly"])
        await a.sync()
        self.assertFalse(a.tasks.board()["readOnly"])
        self.assertEqual(a.state.domain_revision, 1)

    async def test_reconnect_repairs_lost_decision_without_waiting_for_peer_timers(self):
        a, b, c = await self.cut()
        before = b.journal.position()
        # Both remote voters miss the decision after the proposer has
        # collected the votes. Only the proposer runs its next heartbeat.
        with patch.object(a, "broadcast", return_value=None):
            await a.submit("seed", dict(generation=secrets.token_hex(16), entries={},
                                        folders=[], hidden={}, pins=[]))
        self.assertEqual(b.journal.position(), before)
        self.assertEqual(c.journal.position(), before)
        self.assertTrue(b.journal.pending() or c.journal.pending())
        a.last_majority = 0
        self.assertTrue(a.tasks.board()["readOnly"])
        await a.sync()
        for node in (b, c):
            self.assertEqual(node.journal.position(), a.journal.position())
            self.assertFalse(node.journal.pending())
        self.assertFalse(a.tasks.board()["readOnly"])
        await a.barrier()
        # The repair only delivers the original, majority-signed decision.
        await a.sync()
        self.assertEqual(a.state.slot, before[0] + 1)
        self.assertEqual(a.state.plans[self.key]["revision"], self.revision)
        for node in (a, b, c):
            for p in node.printers:
                p.client.publish.assert_not_called()

    async def test_reorder_during_a_directory_import_between_two_survivors(self):
        a, b, _ = await self.cut()
        for k in "ab":
            self.wire(k, "ab")
        self.wire("c", "c")
        await self.poll("ab")
        await a.barrier()
        broadcast = b.broadcast
        generation = secrets.token_hex(16)
        op = secrets.token_hex(16)
        reorder = dict(physical=self.key, revision=self.revision,
                       action="reordered", entries=self.entries[::-1])

        async def delayed(message):
            self.assertTrue(a.journal.pending())
            self.assertFalse(a.tasks.board()["readOnly"])
            self.assertNotIn((b.me, generation), a.state.directory.seeds)
            result = await a.submit("queue", reorder, op=op)
            self.assertEqual(result, await a.submit("queue", reorder, op=op))
            self.assertIn((b.me, generation), a.state.directory.seeds)
            await broadcast(message)

        with patch.object(b, "broadcast", delayed):
            await b.submit("seed", dict(generation=generation, entries={}, folders=[], hidden={}, pins=[]))
        self.assertEqual(a.journal.position(), b.journal.position())
        for site in (a, b):
            plan = site.state.plans[self.key]
            self.assertEqual(plan["revision"], self.revision + 1)
            self.assertEqual([row["taskId"] for row in plan["items"]], self.order[::-1])
            self.assertFalse(site.journal.pending())

    async def test_background_vote_preserves_edit_affordance_but_not_a_send_permit(self):
        a, b, c = await self.cut()
        for k in "ab":
            self.wire(k, "ab")
        self.wire("c", "c")
        await self.poll("ab")
        await a.barrier()
        broadcast = b.broadcast
        before = a.tasks.board()
        self.assertFalse(before["readOnly"])

        async def delayed(message):
            # The other voter has durably accepted a background update,
            # but its final certificate has not crossed the network yet.
            self.assertTrue(a.journal.pending())
            self.assertEqual(a.tasks.board()["devices"], before["devices"])
            self.assertFalse(a.tasks.board()["readOnly"])
            with self.assertRaises(Conflict):
                await a.barrier()
            with patch.object(a.journal, "accepted_at", time.monotonic() - 13):
                self.assertTrue(a.tasks.board()["readOnly"])
            with patch.object(a.journal, "accepted_at", 0):
                self.assertTrue(a.tasks.board()["readOnly"])
            with patch.object(a, "last_majority", time.monotonic() - 16):
                self.assertTrue(a.tasks.board()["readOnly"])
            await broadcast(message)

        with patch.object(b, "broadcast", delayed):
            await b.submit("domains", dict(revision=0, domains={k: "test" for k in b.state.joined}))
        self.assertFalse(a.journal.pending())
        self.assertEqual(a.state.domain_revision, 1)
        await a.barrier()

        async def queue_change(message):
            self.assertTrue(a.journal.pending())
            self.assertTrue(a.tasks.board()["readOnly"])
            await broadcast(message)

        with patch.object(b, "broadcast", queue_change):
            await b.submit("queue", dict(physical=self.key, revision=self.revision,
                                         action="reordered", entries=self.entries[::-1]))
        self.assertFalse(a.tasks.board()["readOnly"])
        self.assertEqual(a.state.plans[self.key]["revision"], self.revision + 1)
        for site in (a, b, c):
            for printer in site.printers:
                printer.client.publish.assert_not_called()

    async def behind(self, a, b, c, kind, data):
        before = a.state.slot
        self.wire("a", "a")
        for peer in "bc":
            self.wire(peer, "bc")
        await self.poll("bc")
        await b.submit(kind, data)
        self.assertEqual(c.state.slot, before + 1)
        for peer in "abc":
            self.wire(peer, "abc")
        await self.poll("abc")
        # HTTP and membership have recovered. No background journal tick yet.
        self.assertEqual(a.state.slot, before)

    async def test_vote_catches_up_before_claim_without_second_publish(self):
        a, b, c = await self.cut()
        args = await self.prepare(a)
        await self.behind(a, b, c, "domains", dict(revision=0, domains={k: "test" for k in b.state.joined}))
        a.printers[0].state_updated = time.time()
        a.printers[0].client.publish.side_effect = OSError("missing reply")
        result = await a.reprints.start(**args)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(a.state.domain_revision, 1)
        self.assertEqual(len(a.state.attempts), 1)
        a.printers[0].client.publish.assert_called_once()
        self.assertEqual(a.journal.position(), c.journal.position())

    async def test_vote_does_not_rebase_confirmation_over_a_reordered_plan(self):
        a, b, c = await self.cut()
        args = await self.prepare(a)
        await self.behind(a, b, c, "queue", dict(physical=self.key, revision=self.revision,
                                                 action="reordered", entries=self.entries[::-1]))
        with self.assertRaises((HTTPException, Conflict)):
            await a.reprints.start(**args)
        self.assertEqual(a.journal.position(), c.journal.position())
        self.assertFalse(a.state.attempts)
        a.printers[0].client.publish.assert_not_called()

    async def test_vote_does_not_rebase_over_a_new_electorate(self):
        a, b, c = await self.cut()
        # A quorum cannot shrink a three-seat electorate just because one
        # voter is unreachable. Install a real, authorized replacement.
        membership.enroll(b.room, self.d)
        await self.poll()
        self.d.center.enable()
        await self.converge("abcd")
        with self.assertRaises(Conflict):
            await b.submit("council", dict(voters=sorted([b.me, c.me])))
        await self.behind(a, b, c, "council", dict(voters=sorted([b.me, c.me, self.d.center.me])))
        with self.assertRaisesRegex(Conflict, "授权已变化"):
            await a.submit("queue", dict(physical=self.key, revision=self.revision,
                                         action="reordered", entries=self.entries[::-1]))
        self.assertEqual(a.journal.position(), c.journal.position())
        self.assertEqual(a.state.plans[self.key]["revision"], self.revision)

    async def test_missing_storage_does_not_bootstrap_an_approved_voter(self):
        a, b, c = await self.cut()
        path = a.vault.path
        a.disconnect()
        # Simulate loss in this test's private home. A previously approved
        # identity with neither database nor counter cannot start over.
        path.rename(path.with_suffix(".unavailable"))
        path.with_suffix(".floor").rename(path.with_suffix(".counter-unavailable"))
        a = membership.reboot(self, "a").center
        self.assertFalse(a.ready())
        self.assertTrue(a.problem)
        with self.assertRaises(Conflict):
            a.enable()
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix(".floor").exists())
        with self.assertRaises(QueueConflict):
            a.history.reserve_reprint("test")
        self.assertEqual(b.state.slot, c.state.slot)

    async def test_leader_lost_between_accept_and_learn(self):
        a, b, c = await self.cut()
        request = dict(physical=self.key, action="removed", entry=self.entries[0],
                       taskId=self.order[0], revision=self.revision)
        op = secrets.token_hex(16)
        # Votes are on disk, but the proposer has never learned or broadcast
        # the decision. Reboot the surviving acceptors, then isolate the writer.
        with patch.object(a.journal, "learn", side_effect=Crash):
            with self.assertRaises(Crash):
                await a.submit("queue", request, op=op)
        for center in (b, c):
            center.disconnect()
        b = membership.reboot(self, "b").center
        c = membership.reboot(self, "c").center
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        await self.converge("bc", 2)
        for center in (b, c):
            self.assertFalse(center.journal.pending())
            self.assertEqual([r["taskId"] for r in center.state.plans[self.key]["items"]], self.order[1:])
            self.assertEqual(center.state.plans[self.key]["revision"], self.revision+1)
        for k in "abc":
            self.wire(k, "abc")
        await self.poll("abc")
        await self.converge("abc", 2)
        before = a.state.slot
        await a.submit("queue", request, op=op)
        self.assertEqual(a.state.slot, before)
        with self.assertRaises(Conflict):
            await a.submit("queue", dict(request, taskId=self.order[1]), op=op)

    async def test_voting_floor_rejects_a_replayed_database(self):
        a, b, c = await self.cut()
        with tempfile.TemporaryDirectory() as folder:
            # Preserve a valid historical DB, then make a later majority edit.
            a.vault.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            old = Path(folder) / "prior"
            shutil.copyfile(a.vault.path, old)
            await a.submit("queue", dict(physical=self.key, action="removed", entry=self.entries[0],
                                         taskId=self.order[0], revision=self.revision))
            path, group, key = a.vault.path, a.log.group, a.room.key
            a.disconnect()
            shutil.copyfile(old, path)
            with self.assertRaises(ValueError):
                Store(a.home, key, group)
            a = membership.reboot(self, "a").center
            self.assertFalse(a.ready())
            self.assertTrue(a.problem)
            with self.assertRaises(QueueConflict):
                a.history.reserve_reprint("test")
            self.assertEqual([r["taskId"] for r in b.state.plans[self.key]["items"]], self.order[1:])

    async def test_bad_ciphertext_requires_a_verified_repair(self):
        a, b, c = await self.cut()
        sha = self.obj.info["sha256"]
        b.vault.db.execute("UPDATE pieces SET value=zeroblob(48) WHERE sha=?", (sha,))
        self.wire("b", "b")
        with self.assertRaises(Conflict):
            await b.content.read(sha)
        self.assertFalse(b.vault.has(sha))
        self.wire("b", "bc")
        self.wire("c", "bc")
        await self.poll("bc")
        self.assertEqual(await b.content.read(sha), self.obj.buf.getvalue())

    async def test_unused_and_consumed_claims_have_different_recovery(self):
        a, b, c = await self.cut()
        p = a.printers[0]
        token = (await self.prepare(a))["token"]
        ticket = a.reprints.tickets[token]
        sender = a.tasks.dispatch(ticket)
        await sender.reserve(self.obj, ticket.plan, [0, 2])
        await self.assert_busy(b)
        await sender.close()
        self.assertIsNone(b.state.plans[self.key]["active"])
        self.assertEqual(b.state.tasks[self.order[0]]["status"], "queued")
        token = (await self.prepare(a))["token"]
        ticket = a.reprints.tickets[token]
        sender = a.tasks.dispatch(ticket)
        await sender.reserve(self.obj, ticket.plan, [0, 2])
        await sender.consume(dict(sequence_id="100112345", subtask_name="indeterminate"))
        await sender.close()
        await self.assert_busy(b)
        self.wire("a", "a")
        for k in "bc":
            self.wire(k, "bc")
        await self.poll("bc")
        with patch("time.time", return_value=time.time()+3600):
            await b.tasks.reconcile()
            await self.assert_busy(b)
        self.assertEqual(c.state.plans[self.key]["active"]["state"], "uncertain")
        self.assertEqual(len(c.state.plans[self.key]["items"]), 2)
        self.assertTrue(all(not d.client.publish.called for d in (p, b.printers[0])))

    async def assert_busy(self, center):
        with self.assertRaises((QueueConflict, Conflict, HTTPException)):
            await self.prepare(center)

    async def test_owner_resumes_after_other_side_has_majority(self):
        a, b, c = await self.cut()
        paused = asyncio.Event()
        resume = asyncio.Event()
        original = a.tasks.dispatch
        def dispatch(ticket):
            sender = original(ticket)
            run = sender.consume
            async def consume(cmd):
                await run(cmd)
                paused.set()
                await resume.wait()
            sender.consume = consume
            return sender
        self.enterContext(patch.object(a.tasks, "dispatch", side_effect=dispatch))
        args = await self.prepare(a)
        start = asyncio.create_task(a.reprints.start(**args))
        try:
            await asyncio.wait_for(paused.wait(), 3)
            self.wire("a", "a")
            for k in "bc":
                self.wire(k, "bc")
            await self.poll("bc")
            await self.assert_busy(b)
            await b.tasks.reconcile()
            b.printers[0].client.publish.assert_not_called()
            a.printers[0].state_updated -= 120
        finally:
            resume.set()
            with self.assertRaises((HTTPException, Conflict)):
                await start
        for p in (a.printers[0], b.printers[0]):
            p.client.publish.assert_not_called()
        for node in (a, b, c):
            self.assertEqual(node.state.plans[self.key]["active"]["state"], "uncertain")
            self.assertEqual(len(node.state.plans[self.key]["items"]), 2)

    async def test_late_member_has_local_fence_and_no_replay_after_removal(self):
        a, b, c = await self.cut()
        d = self.d
        membership.enroll(b.room, d)
        await self.poll()
        d.center.enable()
        await self.converge("abcd")
        self.assertTrue(d.center.ready())
        self.assertIn(self.key, d.center.tasks.guards)
        packet, _ = d.center.channel.packet(a.me, "probe", {})
        old = d.center.me
        card = d.workspace.status()["local"]
        await c.membership(dict(action="remove", group=c.log.group, version=c.log.version,
            node=card["node"], fingerprint=card["fingerprint"]))
        await self.poll()
        self.assertIn(old, a.state.banned)
        self.assertFalse(d.center.ready())
        self.assertTrue(c.state.devices[self.key]["rotate"])
        self.assertFalse(c.devices.profile(self.key))
        with self.assertRaises(ValueError):
            a.channel.open(old, packet)
        d = membership.reboot(self, "d").center
        d.config["devices"] = [self.row]
        self.assertFalse(d.ready())
        with self.assertRaises(QueueConflict):
            d.history.reserve_reprint("test")

    async def test_earlier_personal_check_cannot_survive_change_of_roll(self):
        a, b, c = await self.cut()
        args = await self.prepare(b)
        p = b.printers[0]
        p.data["ams"]["ams"][0]["tray"][0]["tray_uuid"] = "NEW-RFID"
        with self.assertRaises(HTTPException):
            await b.reprints.start(**args)
        self.assertIsNone(a.state.plans[self.key]["active"])
        p.client.publish.assert_not_called()
        with self.assertRaises(HTTPException):
            await b.reprints.start(**args)

    async def test_realms_audit_and_position_compare_and_swap(self):
        a, b, c = await self.cut()
        await a.content.audit_peers(a.content.entries())
        manifest = a.content.manifest()
        self.assertTrue(all(r["copies"] >= 2 and not r["protected"] for r in manifest))
        async with self.hosts["a"].browser() as browser:
            before = (await browser.get("/manage/studio/health")).json()
            settings = dict(revision=before["domainRevision"], version=before["version"],
                epoch=before["epoch"], domains={r["node"]: "same room" for r in before["members"]})
            self.assertEqual((await browser.post("/manage/studio/domains", json=settings)).status_code, 200)
            await a.content.audit_peers(a.content.entries())
            self.assertTrue(all(r["domains"] == 1 and not r["protected"] for r in a.content.manifest()))
            self.assertEqual((await browser.post("/manage/studio/domains", json=settings)).status_code, 409)
            settings["revision"] += 1
            settings["domains"][before["local"]] = "different power"
            self.assertEqual((await browser.post("/manage/studio/domains", json=settings)).status_code, 200)
            await a.content.audit_peers(a.content.entries())
            self.assertTrue(all(r["protected"] for r in a.content.manifest()))
            result = (await browser.post("/manage/studio/audit", json={"verify": True})).json()
            self.assertEqual(result["listed"], result["recovered"])
            self.assertEqual(result["missing"], [])
            self.assertEqual(result["verifiedRevision"], a.state.slot)
        self.wire("b", "b")
        await b.content.audit_peers(b.content.entries())
        self.assertTrue(all(r["copies"] == 1 and not r["protected"] for r in b.content.manifest()))
        b.devices.credentials.clear()
        result = await b.content.verify_recovery()
        self.assertEqual(result["listed"], result["recovered"])
        self.assertFalse(result["protected"])
