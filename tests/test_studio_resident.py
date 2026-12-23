"""A device grant never delegates message delivery. Bot calls are local fakes."""
import time
from unittest.mock import AsyncMock, patch

import test_membership as members
from test_resident import TOKEN
from test_studio_center import Lab


class IndependentService(Lab):
    async def test_founder_is_a_voter_and_issuer_but_not_the_runner(self):
        import studio_members as sm
        a, b, c = await self.start()
        issuer, runner, spare = (x.room.chat.bridge for x in (a, b, c))
        self.assertTrue(all(x.r.ready() for x in (issuer, runner, spare)))
        issuer.configure(TOKEN, {runner.r.me: 80, spare.r.me: 20}, False)
        self.cfg = issuer.config()
        self.base = int(time.time()//60)*60 + 8
        root = issuer.prefix(self.cfg)
        binding = {"studio": dict(dest=dict(chat_id=-1), outgoing=True)}
        issuer.r.put(root+"routes", binding)
        issuer.r.put(root+"cursor", 95)
        issuer.r.put(root+"binding", dict(digest="unused", expires=int(time.time())+120))
        issuer.r.put(root+"out/last", dict(status="unknown"))
        await self.poll("abc", turns=4)
        self.assertIn(a.me, a.state.voters)
        self.assertIn(a.me, self.cfg["voters"])
        self.assertNotIn(a.me, self.cfg["priority"])
        for k in "bc":
            self.wire(k, "bc")
        self.wire("a", "a")
        await b.barrier()
        for t in range(0, 129, 4):
            active = await self.step("bc", t)
        self.assertEqual(active, ["b"])
        await c.revoke(a.me)
        members.remove(c.room, a.room)
        await self.poll("bc")
        self.assertIsNone(runner.config())
        self.assertIsNone(runner.r.get(root+"binding"))
        self.assertEqual(runner.r.get(root+"cursor"), 95)
        self.assertEqual(runner.routes(self.cfg), binding)
        self.assertEqual(runner.receipt(root+"out/last")["status"], "unknown")
        with self.assertRaises(KeyError):
            runner.secret(self.cfg)
        # A new member receives witnessed historical state but cannot
        # inherit a usable token or invent a new electorate.
        members.enroll(c.room, self.d)
        for k in "bcd":
            self.wire(k, "bcd")
        await self.poll("bcd", turns=5)
        fresh = self.d.chat.bridge
        self.assertIsNone(fresh.config())
        self.assertIsNone(fresh.r.get(root+"binding"))
        self.assertEqual(fresh.r.get(root+"cursor"), 95)
        self.assertEqual(fresh.routes(self.cfg), binding)
        self.assertEqual(fresh.receipt(root+"out/last")["status"], "unknown")
        with c.room.chat.db() as db:
            packet = spare.r.page(db, ["", 0])
        self.assertIn("history", packet)
        bad = dict(packet, rows=[row for row in packet["rows"] if row["key"] != root+"cursor"])
        with self.d.chat.db() as db, db:
            with self.assertRaises(sm.INVALID):
                fresh.r.ingest(db, "c", c.room.chat.epoch, bad)
        fresh.configure(TOKEN, {fresh.r.me: 50}, False)
        self.assertEqual(fresh.config()["voters"], self.cfg["voters"])
        self.assertEqual(fresh.routes(fresh.config()), binding)
        self.assertNotIn(fresh.r.me, fresh.config()["voters"])

    async def provision(self):
        await self.start()
        issuer, spare, witness, runner = services = [x.chat.bridge for x in (self.a,self.b,self.c,self.d)]
        self.assertTrue(all(x.r.ready() for x in services[:3]))
        self.assertFalse(any(x.config() for x in services))
        issuer.configure(TOKEN, {spare.r.me: 20}, False)
        voters = issuer.config()["voters"]
        members.enroll(self.c, self.d)
        await self.poll()
        self.d.center.enable()
        await self.converge("abcd")
        self.assertTrue(runner.r.ready())
        issuer.configure(TOKEN, {spare.r.me: 20, runner.r.me: 90}, False)
        self.cfg = issuer.config()
        self.assertEqual(self.cfg["voters"], voters)
        self.assertNotIn(runner.r.me, voters)
        self.root = issuer.prefix(self.cfg)
        self.dest = dict(chat_id=-42)
        self.binding = {"studio": dict(dest=self.dest, outgoing=True)}
        issuer.r.put(self.root+"routes", self.binding)
        await self.poll(turns=4)
        for s in services:
            self.assertEqual(s.config(), self.cfg)
        self.base = int(time.time()//60)*60 + 8
        return services

    async def step(self, keys, delta):
        now = self.base + delta
        for k in keys:
            s = self.hosts[k].room.chat.bridge
            if s.r.me in self.cfg["priority"]:
                s.lease.health(True, now)
            s.lease.pulse(self.cfg, now, s.acks(self.cfg))
        await self.poll(keys, turns=2)
        winners = [k for k in keys if self.hosts[k].room.chat.bridge.lease.allowed(self.cfg, now)]
        self.assertLessEqual(len(winners), 1)
        return winners

    async def test_two_distinct_losses_cold_takeover_minority_and_receipts(self):
        issuer, _, witness, runner = await self.provision()
        with self.assertRaises(KeyError):
            witness.secret(self.cfg)
        with self.assertRaises(KeyError):
            issuer.secret(self.cfg)
        key = self.root+"out/first"
        for t in (0, 4, 8):
            winners = await self.step("abcd", t)
        self.assertEqual(winners, ["d"])
        with patch("time.time", return_value=self.base+8):
            await runner.deliver(self.cfg, key, self.dest, "first", None)
        for t in (11, 14, 17):
            await self.step("abcd", t)
        with patch("time.time", return_value=self.base+18), patch.object(
                runner, "api", new=AsyncMock(side_effect=TimeoutError)) as send:
            with self.assertRaises(TimeoutError):
                await runner.deliver(self.cfg,key,self.dest,"first",None)
            send.assert_awaited_once()
        # Simulate sudden power loss *before* the final state reaches anyone.
        # Only a majority-acknowledged reservation has survived.
        for k in "ad":
            self.hosts.pop(k).room.center.disconnect()
        self.b.center.disconnect()
        spare = members.reboot(self, "b").chat.bridge
        self.assertEqual(spare.config(), self.cfg)
        self.assertEqual(spare.secret(self.cfg), TOKEN)
        self.assertEqual(spare.routes(self.cfg), self.binding)
        self.assertEqual(spare.receipt(key)["status"], "reserved")
        self.assertFalse(spare.lease.allowed(self.cfg, self.base+18))
        for t in range(20, 139, 4):
            winners = await self.step("bc", t)
        self.assertEqual(winners, ["b"])
        new = self.root+"out/second"
        with patch.object(spare, "api", new=AsyncMock(return_value={"message_id": 17})) as send:
            with patch("time.time", return_value=self.base+t):
                await spare.deliver(self.cfg,key,self.dest,"first",None)
                self.assertEqual(spare.receipt(key)["status"], "unknown")
                await spare.deliver(self.cfg,new,self.dest,"second",None)
                send.assert_not_called()
            for t in (140, 143, 146):
                await self.step("bc", t)
            with patch("time.time", return_value=self.base+t):
                await spare.deliver(self.cfg,new,self.dest,"second",None)
                await spare.deliver(self.cfg,new,self.dest,"second",None)
                send.assert_awaited_once()
                self.assertEqual(spare.receipt(new)["status"], "sent")
            self.wire("b","b")
            for t in range(150, 263, 5):
                winners = await self.step("b", t)
            self.assertFalse(winners)
            with patch("time.time", return_value=self.base+t):
                await spare.deliver(self.cfg,self.root+"out/minority",self.dest,"third",None)
                send.assert_awaited_once()
                self.assertFalse(spare.receipt(self.root+"out/minority"))

    async def test_late_reservation_cannot_erase_vote_or_prior_outcome(self):
        issuer, spare, witness, runner = await self.provision()
        for status in ("reserved", "unknown", "sent"):
            key = self.root+"out/"+status
            record = dict(status=status, owner=runner.r.me, term=1, dest=self.dest)
            runner.r.put(key, record)
            for peer in "acd":
                self.wire(peer, "acd")
            self.wire("b","b")
            await self.poll("acd")
            self.assertFalse(spare.receipt(key))
            # B was missing the record. Its later reservation must not obtain
            # a quorum by overwriting a previously acknowledged attempt.
            # Install the rival directly in B's isolated database only.
            rival = dict(record, status="reserved", owner=spare.r.me, term=2)
            spare.r.put(key, rival)
            self.assertEqual(spare.receipt(key), rival)
            for peer in (issuer, witness):
                with peer.board.db() as db, db:
                    peer.r.merge(db, spare.r.rows[key])
                self.assertEqual(peer.receipt(key), record)
            if status == "unknown":
                old = runner.r.rows[key]
                issuer.change(dict(action="retry", key=key))
                self.assertFalse(issuer.receipt(key))
                issuer.r.put(key, rival)
                self.assertEqual(issuer.r.rows[key]["attempt"], 1)
                with issuer.board.db() as db, db:
                    issuer.r.merge(db, old)
                self.assertEqual(issuer.receipt(key), rival)

    async def test_joint_service_roster_survives_creator_loss_and_return(self):
        from fastapi import HTTPException
        from resident_council import DRAIN
        from contextlib import contextmanager

        issuer, spare, witness, runner = await self.provision()
        start = int(time.time()) + 2
        key = self.root+"out/missing"
        issuer.r.put(key, dict(status="unknown", dest=self.dest))
        issuer.r.put(self.root+"cursor", 660)
        await self.poll()

        @contextmanager
        def at(dt):
            with patch("time.time", return_value=start+dt), patch(
                    "time.time_ns", return_value=(start+dt)*10**9):
                yield

        new = sorted([spare.r.me, witness.r.me, runner.r.me])
        move = dict(action="voters", version=self.cfg["version"], voters=new, confirm=True)
        # Even with a device majority, there is no service majority yet.
        with self.assertRaises(HTTPException):
            spare.change(move)
        for k in "bcd":
            self.wire(k, "bcd")
        self.wire("a","a")
        with at(0):
            for s in (spare, witness, runner):
                await s.heartbeat()
            await self.poll("bcd")
            with self.assertRaises(HTTPException):
                witness.change(move)
            with self.assertRaises(HTTPException):
                spare.change(dict(move,confirm=False))
            with self.assertRaises(HTTPException):
                spare.change(move)
            # One certified membership decision drives both rosters. This
            # does not count as a stop, a service vote or a delivery grant.
            await self.b.center.submit("council", dict(voters=new))
            self.assertTrue(spare.status()["studioVoters"])
            self.assertFalse(spare.status()["canChange"])
            self.assertEqual(spare.config(), self.cfg)
            for s in (spare, witness, runner):
                await s.heartbeat()
            await self.poll("bcd")
            await spare.heartbeat()
            await runner.heartbeat()
            self.assertFalse(spare.live(self.cfg))
            self.assertEqual(spare.status()["phase"], "changing")
            await self.poll("bcd")
        # B and D form a majority of the new set only. Reboot B and wait
        # beyond expiry. The absent old voter still cannot be bypassed.
        self.b.center.disconnect()
        spare = members.reboot(self, "b").chat.bridge
        for k in "bd":
            self.wire(k, "bd")
        self.wire("a","a")
        self.wire("c","c")
        with at(DRAIN+1):
            await spare.heartbeat()
            await self.poll("bd")
            self.assertEqual(spare.config(), self.cfg)
            self.assertFalse(spare.live(self.cfg))
            for k in "bcd":
                self.wire(k, "bcd")
            await witness.heartbeat()
            await self.poll("bcd")
        with at(2*DRAIN-1):
            await spare.heartbeat()
            self.assertEqual(spare.config(), self.cfg)
        with at(2*DRAIN+3):
            await spare.heartbeat()
            await self.poll("bcd")
            result = spare.config()
            self.assertEqual(result["voters"], new)
            self.assertNotEqual(result["version"], self.cfg["version"])
            self.assertEqual(spare.secret(result), TOKEN)
            self.assertFalse(spare.live(self.cfg))
            for s in (spare,witness,runner):
                self.assertEqual(s.config(), result)
                self.assertEqual(s.receipt(key)["status"],"unknown")
                self.assertEqual(s.r.get(self.root+"cursor"),660)
                self.assertEqual(s.routes(result), self.binding)
            for k in "abcd":
                self.wire(k)
            await self.poll()
            self.assertEqual(issuer.config(), result)
            with self.assertRaises(HTTPException):
                runner.change(move)
            with self.assertRaises(KeyError):
                witness.secret(result)
            # Token rotation and restart keep the certificate, even when
            # the original issuer is later removed from the workspace.
            spare.configure(TOKEN, {runner.r.me: 50}, False)
            await self.poll()
            members.remove(self.c, self.a)
            await self.poll("bcd")
            self.d.center.disconnect()
            restarted = members.reboot(self, "d").chat.bridge
            self.assertEqual(restarted.config()["voters"], new)
            self.assertEqual(restarted.secret(restarted.config()), TOKEN)
            self.assertEqual(restarted.receipt(key)["status"],"unknown")
            self.assertEqual(restarted.routes(restarted.config()), self.binding)
            self.assertEqual(restarted.r.get(self.root+"cursor"),660)
