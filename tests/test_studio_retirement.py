"""Owner-controlled retirement is separate from loss and ordinary revocation."""
import copy
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import studio_members as sm
from studio_council import Council
from studio_plans import Conflict, retirement
import test_membership as membership
from test_studio_tasks import TaskLab


class WithdrawalPlacement(TestCase):
    def test_qualified_survivors_across_domains_keep_full_voter_count(self):
        domains = dict(a="lab", b="lab", c="home", d="lab", e="campus", f="office")
        voters = ["a", "b", "c"]
        state = SimpleNamespace(active=lambda _: set(domains), domains=domains, voters=voters)
        council = Council(SimpleNamespace(state=state, log=None))
        self.assertEqual(council.withdrawal("a", set("bcde")), ["b", "c", "e"])
        self.assertEqual(council.withdrawal("a", set("bcd")), ["b", "c", "d"])
        partial = council.withdrawal("a", set("bc"))
        self.assertEqual(len(partial), 3)
        self.assertTrue(set("bc") <= set(partial))
        self.assertNotIn("a", partial)
        self.assertEqual(voters, ["a", "b", "c"])


class RecoveryLab(TaskLab):
    async def cut(self, count=2):
        a, b, c = await super().cut(count)
        await a.catalog.tick()
        keys = "abcd" if hasattr(self, "spare") else "abc"
        await self.converge(keys)
        if c.state.streams:
            await c.checkpoint()
        await self.converge(keys)
        for k in keys:
            await self.hosts[k].room.center.content.tick()
        return a, b, c

    def request(self, c, a):
        card = c.log.active[a.me]
        return dict(group=c.log.group, version=c.log.version, epoch=c.state.epoch,
                    node = card["node"], fingerprint=sm.fingerprint(card),
                    stopped = True, custody=True, keepDeviceCodes=True)


class Retirement(RecoveryLab):
    def isolate(self):
        for name in "bc":
            self.wire(name, "bc")
        self.wire("a", "a")

    async def test_data_only_source_must_have_an_explicit_complete_scan(self):
        a, b, c = await self.start()
        self.isolate()
        with self.assertRaises(Conflict):
            await c.retire(self.request(c, a))
        self.assertIn(a.me, c.log.active)
        for key in "abc":
            self.wire(key, "abc")
        await self.poll("abc")
        await a.catalog.tick()
        await self.converge()
        await b.content.tick()
        await c.content.tick()
        coverage = [row for row in c.state.coverage.values() if row["source"] == a.me]
        self.assertEqual(len(coverage), 1)
        self.assertTrue(coverage[0]["complete"])
        self.assertEqual(coverage[0]["devices"], [])
        self.isolate()
        await c.retire(self.request(c, a))
        self.assertIn(a.me, c.state.retirements)

    async def test_trusted_source_offline_remains_fenced_after_reboot(self):
        a, b, c = await self.cut()
        key, request = a.me, self.request(c, a)
        desc = copy.deepcopy(c.state.devices[self.key])
        plans = copy.deepcopy(c.state.plans)
        self.isolate()
        async with self.hosts["c"].browser() as ui:
            result = await ui.post("/manage/studio/retire", json=request)
            self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn(key, c.log.active)
        self.assertNotIn(key, c.state.voters)
        self.assertEqual(set(c.state.voters), {b.me, c.me})
        await self.poll("bc")
        await self.converge("bc")
        for item in b, c:
            self.assertFalse(item.state.authorized(key))
            self.assertEqual(item.state.plans, plans)
            self.assertEqual(item.state.devices[self.key], desc)
            self.assertEqual(item.devices.profile(self.key)["row"]["code"], self.actual["code"])
            self.assertFalse(item.state.attempts)
        b.disconnect()
        restored = membership.reboot(self, "b").center
        self.assertTrue(restored.ready())
        self.assertEqual(restored.state.plans, plans)
        self.assertIn(key, restored.state.banned)
        self.assertIsNotNone(restored.devices.profile(self.key))
        self.assertTrue(a.tasks.guards)
        for p in a.printers:
            p.client.publish.assert_not_called()

    async def test_stop_and_custody_and_correct_fingerprint_required(self):
        a, b, c = await self.cut()
        request = self.request(c, a)
        head = c.state.head
        with patch.object(c.room, "connected", return_value=True):
            with self.assertRaises(Conflict):
                await c.retire(request)
        self.isolate()
        for changed in (dict(custody=False), dict(stopped=1), dict(keepDeviceCodes=False),
                        dict(epoch=0), dict(fingerprint="bad"), dict(unchecked=True)):
            with self.assertRaises(Conflict):
                await c.retire(request | changed)
        self.assertEqual(c.state.head, head)
        with self.assertRaises(Conflict):
            await c.submit("retire", dict(target=a.me, voters=c.council(a.me), custody=True, receipts={}))
        self.assertTrue(c.state.authorized(a.me))

    async def test_wrong_missing_or_stale_survivor_receipt_fails(self):
        a, b, c = await self.cut()
        self.isolate()
        voters = c.council(a.me)
        request = retirement(c.state, c.me, a.me, c.log.version, voters)
        proofs = {peer.me: await peer.retirement_receipt(c.me, request) for peer in (b, c)}
        data = dict(target=a.me, voters=voters, custody=True, receipts=proofs)
        for change in (dict(receipts={b.me: proofs[b.me]}), dict(receipts=proofs | {b.me: proofs[c.me]}),
                       dict(custody=False), dict(target=b.me)):
            with self.assertRaises((Conflict, ValueError, *sm.INVALID)):
                c.state.transition(c.journal.command("retire", data | change), c.log, live=True)
        with patch("studio_consensus.time.time", return_value=time.time() + 800):
            with self.assertRaises(Conflict):
                c.state.transition(c.journal.command("retire", data), c.log, live=True)
        self.assertTrue(c.state.authorized(a.me))

    async def test_no_bypass_of_unmigrated_or_unverified_source(self):
        a, b, c = await self.devices()
        self.isolate()
        with self.assertRaises(Conflict):
            await c.retire(self.request(c, a))
        self.assertTrue(c.state.authorized(a.me))

    async def test_local_fence_and_readable_copies_required(self):
        a, b, c = await self.cut()
        self.isolate()
        request = self.request(c, a)
        with patch.dict(c.tasks.guards, clear=True):
            with self.assertRaises(Conflict):
                await c.retire(request)
        with patch.object(c.devices, "profile", return_value=None):
            with self.assertRaises(Conflict):
                await c.retire(request)
        c.vault.discard(c.state.plans[self.key]["items"][0]["file"]["sha"])
        with self.assertRaises((Conflict, FileNotFoundError)):
            await c.retire(request)
        self.assertIn(a.me, c.log.active)

    async def test_require_source_coverage_and_no_unresolved_receipt_or_rotation(self):
        a, b, c = await self.cut()
        self.isolate()
        voters = c.council(a.me)

        def blocked():
            with self.assertRaises(Conflict):
                retirement(c.state, c.me, a.me, c.log.version, voters)

        with patch.dict(c.state.coverage, clear=True):
            blocked()
        with patch.dict(c.state.frozen_sources, clear=True):
            blocked()
        with patch.dict(c.state.plans[self.key], active={"state": "uncertain"}):
            blocked()
        with patch.dict(c.state.devices[self.key], rotate=True):
            blocked()
        self.assertIn(a.me, c.log.active)

    async def test_interrupted_removal_continues_without_another_election(self):
        a, b, c = await self.cut()
        self.isolate()
        request = self.request(c, a)
        with patch.object(c.room.workspace, "change", side_effect=OSError("power")):
            with self.assertRaises(OSError):
                await c.retire(request)
        self.assertIn(a.me, c.state.banned)
        self.assertIn(a.me, c.log.active)
        epoch = c.state.epoch
        await c.retire(request)
        self.assertNotIn(a.me, c.log.active)
        self.assertEqual(c.state.epoch, epoch)
        self.assertFalse(c.state.devices[self.key]["rotate"])

    async def test_only_owner_loopback_can_confirm_physical_custody(self):
        from fastapi import HTTPException
        from starlette.requests import Request
        _, _, c = await self.cut()
        self.isolate()
        async with self.hosts["c"].browser() as client:
            route = next(r for r in client._transport.app.routes if getattr(r, "path", "") == "/manage/studio/retire")
            for ip, remote, shortcut in [("192.0.2.33", False, False), ("127.0.0.1", True, False),
                                         ("127.0.0.1", False, True), (None, False, False)]:
                req = Request({"type": "http", "client": (ip, 8888) if ip else None, "headers": [],
                               "labtender.remote": remote, "labtender.shortcut": shortcut})
                with patch.object(c, "local"), self.assertRaises(HTTPException) as err:
                    await route.endpoint(req)
                self.assertEqual(err.exception.status_code, 403)


class OfflineSurvivor(RecoveryLab):
    async def start(self, keys="abcd"):
        a, b, c, d = await super().start(keys)
        voters = sorted((a.me, b.me, c.me))
        if a.state.voters != voters:
            await a.submit("council", dict(voters=voters))
            await self.converge(keys)
        self.spare = d
        return a, b, c

    def limit(self, keys):
        for name in "abcd":
            self.wire(name, keys if name in keys else name)

    async def test_survivor_catches_up_without_reviving_retired_source(self):
        a, b, c = await self.cut()
        d = self.spare
        saved = copy.deepcopy(c.state.plans)
        sha = saved[self.key]["items"][0]["file"]["sha"]
        self.assertIn(self.key, d.tasks.guards)
        d.vault.discard(sha)
        d.content.checked.discard(sha)
        self.limit("bc")
        await c.retire(self.request(c, a))
        self.assertEqual(set(c.state.voters), {b.me, c.me, d.me})
        self.assertNotIn(a.me, c.log.active)
        self.assertIn(a.me, d.log.active)
        with self.assertRaises(Conflict):
            await d.barrier()
        self.limit("bcd")
        await self.poll("bcd")
        await self.converge("bcd")
        await d.content.tick()
        self.assertNotIn(a.me, d.log.active)
        self.assertEqual(d.state.voters, c.state.voters)
        self.assertIn(a.me, d.state.banned)
        self.assertEqual(d.state.plans, saved)
        self.assertTrue(d.vault.read(sha))
        self.assertIn(self.key, d.tasks.guards)
        self.assertTrue(d.devices.profile(self.key))
        self.limit("abcd")
        await self.poll()
        await self.converge("bcd")
        for peer in (b, c, d):
            self.assertNotIn(a.me, peer.log.active)
            self.assertFalse(peer.state.authorized(a.me))
            self.assertEqual(peer.state.plans, saved)
            self.assertFalse(peer.state.attempts)
        self.assertTrue(a.tasks.guards)
        for p in a.printers:
            p.client.publish.assert_not_called()

    async def test_two_stores_cannot_replace_old_majority(self):
        a, b, c = await self.cut()
        self.limit("cd")
        with self.assertRaises(Conflict):
            await c.retire(self.request(c, a))
        self.assertTrue(c.state.authorized(a.me))
        self.assertEqual(set(c.state.voters), {a.me, b.me, c.me})

    async def test_old_and_new_majorities_cannot_replace_second_copy(self):
        a, b, c = await self.cut()
        self.limit("bc")
        b.vault.discard(c.state.plans[self.key]["items"][0]["file"]["sha"])
        with self.assertRaises(Conflict):
            await c.retire(self.request(c, a))
        self.assertTrue(c.state.authorized(a.me))
        self.assertIn(a.me, c.log.active)
