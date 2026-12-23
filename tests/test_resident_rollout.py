"""Four disposable signed nodes, loopback ASGI only. Never call a real bot."""
import time
from unittest.mock import patch

import resident_council as service
import studio_members as sm
import test_membership as members
from test_resident import TOKEN
from test_studio_center import Lab


class ServiceRollout(Lab):
    """a = issuer, b = stopped Pi 3, c = runner, d = Pi 5."""
    async def provision(self):
        self.request = self.enterContext(patch("telegram_bridge.request", side_effect=AssertionError))
        a, b, c = await self.start()
        self.old = sorted([a.me, b.me, c.me])
        issuer, origin, runner = (r.chat.bridge for r in (self.a, self.b, self.c))
        issuer.configure(TOKEN, {a.me: 50, b.me: 20, c.me: 90}, False)
        self.initial = issuer.config()
        self.assertEqual(self.initial["voters"], self.old)
        self.root = issuer.prefix(self.initial)
        self.unknown = self.root+"out/unknown"
        self.bindings = {"studio": dict(dest=dict(chat_id=-1), outgoing=True)}
        await self.poll("abc")
        origin.r.put(self.unknown, dict(status="unknown", reason="timeout"))
        origin.r.put(self.root+"cursor", 662)
        origin.r.put(self.root+"routes", self.bindings)
        await self.poll("abc")

        members.enroll(self.a, self.d)
        await self.poll()
        d = self.d.center
        d.enable()
        await self.converge("abcd")
        self.interim = sorted([a.me, b.me, d.me])
        self.final = sorted([a.me, c.me, d.me])
        await a.submit("council", dict(voters=self.interim))
        await b.catalog.tick()
        await self.converge("abcd")
        for node in (a, c, d):
            await node.content.tick()
        self.assertTrue(any(r["source"] == b.me and r["complete"] for r in a.state.coverage.values()))
        self.assertEqual(a.state.voters, self.interim)
        self.assertTrue(a.state.automatic)
        self.assertTrue(a.state.streams)
        self.limit("acd")
        await self.converge("acd")
        self.base = (int(time.time() // 60) + 1)*60 + 5
        self.now = self.base
        self.enterContext(patch("time.time", side_effect=lambda: self.now))
        self.enterContext(patch("time.time_ns", side_effect=lambda: self.now*10**9))
        # Existing service is healthy before automatic roster follow starts.
        for delta in (0, 3, 6):
            self.now = self.base + delta
            for key in "acd":
                s = self.bridge(key)
                self.assertEqual(s.config(), self.initial)
                s.current()
                if key != "d":
                    s.lease.health(True, self.now)
                s.lease.pulse(self.initial, self.now, s.acks(self.initial))
            await self.poll("acd", turns=2)
        self.assertTrue(runner.live(self.initial, 8))
        self.assertTrue(a.can_edit())
        return a, b, c, d

    def bridge(self, key):
        return self.hosts[key].room.chat.bridge

    def limit(self, keys):
        for key in "abcd":
            self.wire(key, keys if key in keys else key)

    async def step(self, delta, keys="acd"):
        self.now = self.base + delta
        for key in keys:
            s = self.bridge(key)
            cfg = s.current()
            if cfg and key in "ac":
                s.lease.health(True, self.now)
            await s.heartbeat()
        await self.poll(keys, turns=2)
        owners = [k for k in keys if self.bridge(k).live(self.bridge(k).config(), 8)]
        self.assertLessEqual(len(owners), 1)
        for k in keys:
            s = self.bridge(k)
            if self.b.center.me not in s.r.active:
                self.assertNotIn(self.b.center.me, dict(s.lease.members(s.config(), self.now)))
                self.assertNotEqual(s.lease.winner(s.config(), self.now), self.b.center.me)
        self.request.assert_not_called()
        return owners

    async def withdraw(self):
        a, b = self.a.center, self.b.center
        card = a.log.active[b.me]
        await a.retire(dict(group=a.log.group, version=a.log.version, epoch=a.state.epoch,
                            node=card["node"], fingerprint=sm.fingerprint(card),
                            stopped=True, custody=True, keepDeviceCodes=True))
        await self.poll("acd")
        await self.converge("acd")
        self.assertEqual(a.state.voters, self.final)
        self.assertNotIn(b.me, a.log.active)

    async def assert_recovered(self, proofs):
        for k in "acd":
            s = self.bridge(k)
            config = s.config()
            self.assertEqual(config["voters"], self.final)
            self.assertEqual(config["grant"], self.initial["version"])
            self.assertIsNone(service.plan(s.r, config))
            self.assertEqual(s.routes(config), self.bindings)
            self.assertEqual(s.r.get(self.root+"cursor"), 662)
            self.assertEqual(s.receipt(self.unknown), dict(status="unknown", reason="timeout"))
            self.assertEqual(s.status()["uncertain"], [self.unknown])
            self.assertNotIn(self.b.center.me, [m["key"] for m in s.status()["members"]])
            chain = [v["data"] for name, v in s.r.rows.items() if name.endswith("/proof")]
            self.assertEqual(len(chain), proofs)
            for proof in chain:
                voters = {v["by"] for v in proof["stops"]}
                self.assertNotIn(self.b.center.me, voters)
                self.assertTrue(service.joint(proof["old"], proof["voters"], voters))
                self.assertEqual(proof["inventory"], service.inventory(s.r, config))
        runner = self.bridge("c")
        self.assertEqual(runner.secret(runner.config()), TOKEN)
        await runner.deliver(runner.config(), self.unknown, dict(chat_id=-1), "never replay", None)
        self.request.assert_not_called()
        with self.assertRaises(KeyError):
            self.bridge("d").secret(self.bridge("d").config())

    async def test_live_owner_does_not_drain_for_a_roster_already_awaiting_replacement(self):
        await self.provision()
        for delta in (8, 11):
            self.assertEqual(await self.step(delta), ["c"])
        for k in "acd":
            self.assertIsNone(service.plan(self.bridge(k).r, self.initial))
        await self.withdraw()
        for delta in (13, 15, 13+service.DRAIN-1):
            self.assertFalse(await self.step(delta))
            self.assertEqual(self.bridge("a").config()["version"], self.initial["version"])
        for delta in (56, 58, 63, 67, 70):
            owners = await self.step(delta)
        self.assertEqual(owners, ["c"])
        await self.assert_recovered(1)
        self.c.center.disconnect()
        self.c = members.reboot(self, "c")
        self.limit("acd")
        await self.assert_recovered(1)
        for delta in (72, 75, 78):
            owners = await self.step(delta)
        self.assertEqual(owners, ["c"])
        await self.assert_recovered(1)

    async def test_already_signed_legacy_stop_survives_retirement(self):
        a, _, _, _ = await self.provision()
        issuer = self.bridge("a")
        parent, _ = service.election(issuer.r, self.initial)
        # Simulate an older proposer signing its immutable successor just
        # before removal. All voters already observed the request.
        issuer.r.put(service.suffix(parent)+"request/"+a.me,
                     dict(version=self.initial["version"], voters=self.interim))
        await self.poll("acd")
        self.assertFalse(await self.step(8))
        self.assertTrue(all(self.bridge(k).r.rows.get(
            service.suffix(parent)+"stop/"+self.bridge(k).r.me) for k in "acd"))
        await self.withdraw()
        await self.step(8+service.DRAIN-1)
        self.assertEqual(issuer.config(), self.initial)
        await self.step(8+service.DRAIN+1)
        self.assertEqual(issuer.config()["voters"], self.interim)
        for delta in (51, 53, 55, 92):
            self.assertFalse(await self.step(delta))
            self.assertEqual(issuer.config()["voters"], self.interim)
        for delta in (96, 99, 103, 118, 121, 125):
            owners = await self.step(delta)
        self.assertEqual(owners, ["c"])
        await self.assert_recovered(2)

    async def test_old_request_without_a_stop_does_not_block_a_fresh_candidate(self):
        await self.provision()
        proposer = min((self.bridge("a"), self.bridge("c")), key=lambda s: s.r.me)
        parent, _ = service.election(proposer.r, self.initial)
        proposer.r.put(service.suffix(parent)+"request/"+proposer.r.me,
                       dict(version=self.initial["version"], voters=self.interim))
        await self.poll("acd")
        await self.withdraw()
        self.assertIsNone(service.plan(proposer.r, self.initial))
        # A service page may end between an old request and its stop. A
        # second candidate must not sign a rival stop on pre-request pulses.
        other = self.bridge("c") if proposer is self.bridge("a") else self.bridge("a")
        await other.heartbeat()
        self.assertFalse(other.r.rows.get(service.suffix(parent)+"stop/"+other.r.me))
        # The third new voter is also offline. A and C suffice on each side.
        self.limit("ac")
        for delta in (10, 14, 16, 56, 60, 63, 66, 70):
            owners = await self.step(delta, "ac")
        self.assertEqual(owners, ["c"])
        self.assertEqual(proposer.config()["voters"], self.final)
        self.limit("acd")
        await self.poll("acd")
        await self.assert_recovered(1)

    async def test_retired_intermediate_still_needs_both_sets_and_same_ledger(self):
        a, _, _, _ = await self.provision()
        issuer, runner = self.bridge("a"), self.bridge("c")
        parent, _ = service.election(issuer.r, self.initial)
        issuer.r.put(service.suffix(parent)+"request/"+a.me,
                     dict(version=self.initial["version"], voters=self.interim))
        await self.poll("acd")
        # A + D can stop the proposed service but lack an old majority.
        self.assertFalse(await self.step(8, "ad"))
        await self.withdraw()
        retry = 8+service.DRAIN+1
        self.assertFalse(await self.step(retry, "ad"))
        self.assertEqual(issuer.config(), self.initial)
        # The old majority arrives with a different delivery decision.
        # Existing stops cannot be reused even though the target is unchanged.
        late = self.root+"out/late"
        runner.r.put(late, dict(status="sent"))
        self.assertFalse(await self.step(retry+2, "c"))
        await self.poll("acd")
        self.assertFalse(await self.step(retry+4))
        self.assertFalse(await self.step(retry+4+service.DRAIN-1))
        self.assertEqual(issuer.config(), self.initial)
        await self.step(retry+4+service.DRAIN+1)
        self.assertEqual(issuer.config()["voters"], self.interim)
        self.assertEqual(issuer.receipt(late)["status"], "sent")
        self.assertEqual(issuer.receipt(self.unknown)["status"], "unknown")
