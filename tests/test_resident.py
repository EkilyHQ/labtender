import asyncio
import base64
import io
import json
import time
import unittest
from unittest.mock import patch, AsyncMock

import test_membership as lab
import telegram_bridge as tg
import resident
from PIL import Image

TOKEN="123456789:"+"A"*35

class Service(unittest.IsolatedAsyncioTestCase):
    wire=lab.Members.wire
    poll=lab.Members.poll

    async def asyncSetUp(self):
        await lab.Members.asyncSetUp(self)
        lab.create(self.a)
        lab.enroll(self.a,self.b)
        lab.enroll(self.b,self.c)
        lab.enroll(self.c,self.d)
        await self.poll(turns=5)
        for k,peers in zip("abcd",("b","ac","bd","c")):
            self.wire(k,peers)
        self.hosts2=[x.room.chat.bridge for x in self.hosts.values()]
        for s in self.hosts2:
            self.assertTrue(s.r.ready())
        self.ids=[s.r.me for s in self.hosts2]
        self.mac,self.ubuntu,self.third,self.last=self.hosts2
        self.mac.configure(TOKEN,{self.ids[0]:50,self.ids[1]:80},True)
        await self.poll(turns=5)
        self.cfg=self.mac.config()
        self.assertEqual(self.last.config(),self.cfg)
        self.assertEqual(self.ubuntu.secret(self.cfg),TOKEN)
        self.assertNotIn(TOKEN,json.dumps(self.cfg))
        with self.assertRaises(KeyError):
            self.third.secret(self.cfg)
        self.base=int(time.time()//60)*60+10

    async def step(self,dt,online=None,down=(),alive=None):
        now=self.base+dt
        for i,s in enumerate(self.hosts2):
            if alive is not None and i not in alive: continue
            if i<2:
                s.lease.health(i not in down,now)
            s.lease.pulse(self.cfg,now,s.acks(self.cfg))
        await self.poll(keys=online or "abcd",turns=4)

    async def test_future_pulse_cannot_block_chat_or_vote_or_advance_service_cursor(self):
        src, dest = self.mac, self.ubuntu
        src.board.publish("studio", "ordinary")
        now = time.time()
        future = now + 13
        with patch.object(resident.time, "time_ns", return_value=int(future*1e9)):
            src.lease.health(True, future)
            src.lease.pulse(self.cfg, future, [])
        with src.board.db() as db:
            page = src.board.page(db, ("", 0))
            page["service"] = src.r.page(db, ("", 0))
        key = "pulse/" + src.r.me
        old = dest.r.rows.get(key)
        with dest.board.db() as db, db:
            seen = dest.r.status(db, "a")["seen"]
            for _ in range(2):
                dest.board.ingest(db, "a", page)
            self.assertEqual(dest.r.status(db, "a")["seen"], seen)
            self.assertEqual(dest.r.rows.get(key), old)
            self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE channel='studio'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT pos FROM history_cursors WHERE peer='a'").fetchone()[0], page["end"])
            with patch.object(resident.time, "time_ns", return_value=int(future*1e9)):
                dest.board.ingest(db, "a", page)
            self.assertEqual(dest.r.status(db, "a")["seen"], [page["epoch"], page["service"]["end"]])
            self.assertEqual(dest.r.get(key)["time"], future)
            self.assertNotIn(src.r.me, dict(dest.lease.members(self.cfg, now)))
            self.assertIn(src.r.me, dict(dest.lease.members(self.cfg, future)))
            invalid = dict(src.r.rows[key], at=int((future+15)*1e9))
            with self.assertRaises(resident.sm.INVALID):
                dest.r.ingest(db, "a", page["epoch"], dict(rows=[invalid], end=99))

    async def test_local_clock_rollback_does_not_renew_probe_health(self):
        service = self.mac
        now = self.base + 6
        service.lease.health(True, now)
        with patch.object(service.lease, "covers", return_value=True):
            self.assertTrue(service.lease.allowed(self.cfg, now))
            self.assertTrue(service.lease.allowed(self.cfg, now-.3))
            self.assertFalse(service.lease.allowed(self.cfg, now-2.01))
            with patch.object(resident.time, "monotonic", return_value=service.lease.probed+24):
                self.assertFalse(service.lease.allowed(self.cfg, now-.3))
        service.lease.pulse(self.cfg, now-2.01, [])
        self.assertFalse(service.r.get("pulse/"+service.r.me)["ok"])

    async def test_handoff(self):
        for dt in (0,5,10):
            await self.step(dt)
        self.assertTrue(self.ubuntu.lease.allowed(self.cfg,self.base+10))
        for dt in (15,20,25):
            await self.step(dt,down=(1,))
        self.assertFalse(self.ubuntu.lease.allowed(self.cfg,self.base+25))
        for dt in (40,48,60,65):
            await self.step(dt,down=(1,))
        self.assertTrue(self.mac.lease.allowed(self.cfg,self.base+65))
        for dt in range(70,131,10):
            await self.step(dt)
        self.assertTrue(self.mac.lease.allowed(self.cfg,self.base+130))
        for dt in range(140,191,10):
            await self.step(dt)
        self.assertTrue(self.ubuntu.lease.allowed(self.cfg,self.base+190))
        for dt in range(200,251,10):
            await self.step(dt,alive={0,2,3})
        self.assertTrue(self.mac.lease.allowed(self.cfg,self.base+250))
        lab.remove(self.a,self.b)
        self.assertNotIn(self.ids[1],self.mac.r.active)
        self.assertFalse(self.ubuntu.lease.allowed(self.cfg,self.base+250))

    async def test_issuer_lost_cold_candidate_keeps_binding_and_unknown_receipt(self):
        # A is the founder, secret issuer and current runner. Only its
        # encrypted grant and records already received by B can survive.
        issuer = self.a.workspace.status()["local"]
        service = self.mac
        cfg = self.cfg
        root = service.prefix(cfg)
        dest = dict(chat_id=-10)
        service.r.put(root+"routes", {"studio": dest})
        service.r.put(root+"cursor", 77)
        key = root+"out/unresolved"
        service.r.put(key, dict(status="unknown", dest=dest, reason="TimeoutError"))
        for dt in (0, 5, 10):
            await self.step(dt, down=(1,))
        self.assertTrue(service.lease.allowed(cfg, self.base+10))
        self.hosts.pop("a")
        backup = lab.reboot(self, "b")
        candidate = backup.chat.bridge
        self.hosts2[1] = candidate
        self.assertEqual(candidate.config(), cfg)
        self.assertEqual(candidate.secret(cfg), TOKEN)
        self.assertEqual(candidate.routes(cfg), {"studio": dest})
        self.assertEqual(candidate.r.get(root+"cursor"), 77)
        self.assertEqual(candidate.receipt(key)["status"], "unknown")
        self.assertFalse(candidate.lease.allowed(cfg, self.base+10))
        for dt in range(15, 136, 5):
            await self.step(dt, online="bcd", alive={1, 2, 3})
        self.assertTrue(candidate.lease.allowed(cfg, self.base+135))
        with patch.object(candidate, "api", new=AsyncMock()) as send:
            await candidate.deliver(cfg, key, dest, "fixture", None)
            send.assert_not_called()
        # A missing issuer and a revoked issuer have distinct semantics.
        lab.edit(backup, "remove", node=issuer["node"], fingerprint=issuer["fingerprint"])
        self.assertIsNone(candidate.config())
        self.assertEqual(candidate.receipt(key)["status"], "unknown")
        with self.assertRaises(KeyError):
            candidate.secret(cfg)
        # An explicit new grant for the same bot can use accepted history,
        # but never the retired signer's envelopes or pending bind codes.
        replacement = TOKEN.split(":")[0] + ":" + "C" * 35
        candidate.configure(replacement, {candidate.r.me: 80}, False)
        new = candidate.config()
        self.assertNotEqual(new["version"], cfg["version"])
        self.assertEqual(candidate.secret(new), replacement)
        self.assertEqual(candidate.routes(new), {"studio": dest})
        self.assertEqual(candidate.r.get(root+"cursor"), 77)
        self.assertEqual(candidate.receipt(key)["status"], "unknown")
        with patch.object(candidate, "api", new=AsyncMock()) as send:
            await candidate.deliver(new, key, dest, "fixture", None)
            send.assert_not_called()

    async def test_partition_restart(self):
        for dt in (0,5,10):
            await self.step(dt)
        for k,peers in zip("abcd",("b","a","d","c")):
            self.wire(k,peers)
        for dt in (20,35,45,60,65):
            await self.step(dt)
        self.assertFalse(any(s.lease.allowed(self.cfg,self.base+65) for s in self.hosts2))
        restarted=tg.Bridge(self.b.chat)
        self.assertEqual(restarted.config(),self.cfg)
        restarted.lease.pulse(self.cfg,self.base+66,[])
        self.assertEqual(restarted.r.get("pulse/"+restarted.r.me)["choice"],self.ids[1])

    async def test_continuous_renewal_requires_two_majorities_and_survives_restart(self):
        for dt in (0,5,10,20,29,35,38,44,48):
            await self.step(dt)
        s = self.ubuntu
        boundary = self.base + 50
        for dt in (-4, -1, 0, 1, 4):
            self.assertTrue(s.lease.allowed(self.cfg,boundary+dt,8))
            self.assertFalse(self.mac.lease.allowed(self.cfg,boundary+dt,8))
        # Old binaries see the future durable promise and cannot vote again.
        with s.board.db() as db:
            slot, token = db.execute("SELECT term,choice FROM terms WHERE service='telegram'").fetchone()
            self.assertEqual(slot, boundary//60)
            self.assertEqual(token, self.cfg["version"]+"/"+s.r.me)
        restarted = tg.Bridge(self.b.chat)
        restarted.config()
        restarted.lease.pulse(self.cfg,boundary-1,[])
        row = restarted.r.get("pulse/"+s.r.me)
        self.assertEqual(row["choice"],s.r.me)
        self.assertEqual(row["following"],s.r.me)
        self.assertFalse(restarted.lease.allowed(self.cfg,boundary,8))
        # Members cross the boundary at different times. Count one ballot
        # per voter whether it was published before or after the boundary.
        await self.step(51,alive={0,1})
        self.assertTrue(s.lease.allowed(self.cfg,boundary+1,8))
        self.assertFalse(s.lease.allowed(self.cfg,boundary+30,8))

    async def test_two_voters_keep_renewal_when_last_heartbeats_arrive_before_tail(self):
        # Three fixed voters. The third is offline. The two live peers last
        # heard from each other at :40 and :36 in consecutive minutes.
        self.mac.r.put("telegram", dict(self.cfg, voters=self.ids[:3]))
        await self.poll(turns=4)
        cfg = self.ubuntu.config()
        self.assertEqual(cfg["voters"], self.ids[:3])
        pair = (self.mac, self.ubuntu)
        start = self.base - 10
        for phase in range(0, 126, 2):
            now = start + phase
            for s in pair:
                s.lease.health(True, now)
                s.lease.pulse(cfg, now, [])
            if not (40 < phase <= 62 or 96 < phase <= 118):
                for src, dst in (pair, pair[::-1]):
                    with dst.board.db() as db, db:
                        dst.r.merge(db, src.r.rows["pulse/" + src.r.me])
            if phase >= 10:
                for s in pair:
                    self.assertTrue(s.lease.covers(cfg, now, self.ubuntu.r.me, 8), phase)
                self.assertTrue(self.ubuntu.lease.allowed(cfg, now, 8), phase)
                self.assertFalse(self.mac.lease.allowed(cfg, now), phase)
        # A future promise never prolongs the freshness of the other vote.
        now += resident.FRESH
        self.ubuntu.lease.health(True, now)
        self.ubuntu.lease.pulse(cfg, now, [])
        self.assertFalse(self.ubuntu.lease.allowed(cfg, now))

    async def test_one_recovered_probe_does_not_rotate_equal_priority_owners(self):
        # The owner recovered 49 s before the renewal window. Its peer
        # has been healthy longer, but has exactly the same priority.
        pair = (self.mac, self.ubuntu)
        self.mac.r.put("telegram", dict(self.cfg, voters=self.ids[:3],
                                        priority={k: 50 for k in self.ids[:2]}))
        await self.poll(turns=4)
        cfg = self.mac.config()
        start = self.base - 10
        self.mac.lease.health(True, start - 2)
        for dt in range(0, 190, 2):
            now = start + dt
            for s in pair:
                if s != self.mac or not 92 < dt < 96:
                    s.lease.health(s != self.mac or dt != 92, now)
                s.lease.pulse(cfg, now, [])
            for src, dst in (pair, pair[::-1]):
                with dst.board.db() as db, db:
                    dst.r.merge(db, src.r.rows["pulse/" + src.r.me])
            if dt == 146:
                self.assertEqual(self.mac.lease.since, start + 96)
                self.assertEqual(self.ubuntu.lease.since, start)
            if dt >= 10:
                self.assertTrue(self.mac.lease.allowed(cfg, now, 8), dt)
                self.assertFalse(self.ubuntu.lease.allowed(cfg, now), dt)

    async def _late_probe(self, *, misses=(140,), restart=False, hold_vote=False):
        # Two live voters, one absent. The equal-priority owner misses a probe
        # at :20, succeeds at :26 and has only 23 clean seconds at :49.
        pair = self.mac, self.ubuntu
        self.mac.r.put("telegram", dict(self.cfg, voters=self.ids[:3],
                                        priority={k: 50 for k in self.ids[:2]}))
        await self.poll(turns=4)
        cfg = self.mac.config()
        start = self.base - 10
        self.mac.lease.health(True, start - 2)
        for dt in range(0, 169, 2):
            now = start + dt
            if restart and dt == 146:
                self.mac.lease = resident.Lease(self.mac.r, "telegram")
            for s in pair:
                if dt == 0 or dt % 6 == 2:
                    s.lease.health(s != self.mac or dt not in misses, now, transient=True)
                s.lease.pulse(cfg, now, [])
            for src, dst in (pair, pair[::-1]):
                if hold_vote and src == self.mac and dt >= 152:
                    continue
                with dst.board.db() as db, db:
                    dst.r.merge(db, src.r.rows["pulse/" + src.r.me])
            if 146 <= dt < 152:
                self.assertFalse(any(s.r.get("pulse/" + s.r.me)["following"] for s in pair))
            if dt == 152 and not restart and misses == (140,):
                local = self.mac.r.get("pulse/" + self.mac.r.me)
                self.assertTrue(local["rechecked"])
                self.assertEqual(local["following"], self.mac.r.me)
                self.assertFalse(self.ubuntu.r.get("pulse/" + self.ubuntu.r.me)["following"])
        return cfg, start + 169

    async def test_isolated_miss_keeps_late_renewal_on_time(self):
        cfg, now = await self._late_probe()
        self.assertEqual(self.mac.lease.since, now - 23)
        for s in self.mac, self.ubuntu:
            self.assertEqual(s.lease.winner(cfg, now, 1), self.mac.r.me)
            self.assertTrue(s.lease.covers(cfg, now, self.mac.r.me, 8))
        self.assertTrue(self.mac.lease.allowed(cfg, now, 8))
        self.assertFalse(self.ubuntu.lease.allowed(cfg, now, 8))

    async def test_recovered_owner_needs_its_signed_vote_to_reach_peer(self):
        cfg, now = await self._late_probe(hold_vote=True)
        self.assertFalse(self.ubuntu.r.get("pulse/" + self.ubuntu.r.me)["following"])
        self.assertFalse(self.mac.lease.allowed(cfg, now, 8))

    async def test_restarted_owner_cannot_claim_an_isolated_miss(self):
        cfg, now = await self._late_probe(restart=True)
        self.assertFalse(self.mac.lease.allowed(cfg, now, 8))

    async def test_multiple_misses_do_not_shortcut_the_stability_check(self):
        cfg, now = await self._late_probe(misses=(140, 146))
        self.assertFalse(self.mac.lease.allowed(cfg, now, 8))

    async def test_only_an_isolated_transport_loss_shortens_two_read_only_probes(self):
        bridge = self.mac
        bridge.current()
        lease = bridge.lease
        start = self.base
        for n in range(0, 31, 6):
            lease.health(True, start + n)
        healthy = {"id": self.cfg["bot"]}
        api = AsyncMock(side_effect=[TimeoutError(), healthy, healthy, healthy])
        with patch.object(bridge, "api", api):
            for dt, count in ((36, 1), (37, 1), (38, 2), (40, 3), (42, 3), (46, 4)):
                with patch("time.time", return_value=start + dt):
                    await bridge.probe()
                self.assertEqual(api.await_count, count)
                self.assertEqual(lease._rechecked(start + dt), dt >= 40)
        self.assertTrue(all(call.args[1] == "getMe" for call in api.await_args_list))
        self.assertEqual(lease.since, start + 38)
        self.assertEqual(lease.probe_interval, 6)

    async def test_non_transport_errors_and_expired_health_do_not_accelerate_voting(self):
        for issue, recovery in ((False, 38), (True, 54), (True, 35)):
            lease = resident.Lease(self.mac.r, "telegram")
            for n in range(0, 31, 6):
                lease.health(True, self.base + n)
            lease.health(False, self.base + 36, transient=issue)
            self.assertEqual(lease.probe_interval, 2 if issue else 6)
            for dt in (recovery, recovery + 2):
                lease.health(True, self.base + dt)
                self.assertFalse(lease._rechecked(self.base + dt))
            self.assertEqual(lease.probe_interval, 6)

    async def test_remote_recheck_requires_the_right_term_and_durable_self_vote(self):
        cfg, now = await self._late_probe()
        service = self.ubuntu.lease
        term = int(now // resident.TERM)
        owner = self.mac.r.me
        pulse = service.r.get("pulse/" + owner)
        self.assertTrue(service._stable_owner(owner, pulse, term, now))
        for changed in (dict(failures=1), dict(rechecked=False), dict(rechecked=1),
                        dict(term=term-1), dict(choice=""), dict(following="")):
            self.assertFalse(service._stable_owner(owner, pulse | changed, term, now))
        self.assertFalse(service.covers(cfg, now + resident.FRESH, owner, 8))

    async def test_early_renewal_waits_for_current_owners_signed_vote(self):
        def promises():
            return [s.r.get("pulse/" + s.r.me)["following"] for s in self.hosts2]

        for dt in (0, 5, 10, 15, 20):
            await self.step(dt)
        self.assertEqual(promises(), [""] * 4)  # healthy for less than 24s
        await self.step(24)
        self.assertEqual(promises(), ["", self.ubuntu.r.me, "", ""])
        self.assertIsNone(self.ubuntu.lease.winner(self.cfg, self.base + 24, 1))
        await self.step(26)
        self.assertEqual(promises(), [self.ubuntu.r.me] * 4)
        self.assertTrue(self.ubuntu.lease.allowed(self.cfg, self.base + 26, 22))

    async def test_first_probe_after_restart_cannot_inherit_old_process_stability(self):
        for dt in (0, 5, 10, 15, 20):
            await self.step(dt)
        now = self.base + 24
        restarted = tg.Bridge(self.b.chat)
        self.assertEqual(restarted.config(), self.cfg)
        old = restarted.r.get("pulse/" + restarted.r.me)
        self.assertGreaterEqual(now - old["since"], resident.FRESH)
        self.assertEqual(old["following"], "")
        restarted.lease.health(True, now)
        restarted.lease.pulse(self.cfg, now, [])
        published = restarted.r.get("pulse/" + restarted.r.me)
        self.assertEqual(published["since"], now)
        self.assertFalse(published["following"] or published["rechecked"])
        self.assertEqual(published["choice"], restarted.r.me)

    async def test_one_failed_probe_cannot_initiate_early_renewal(self):
        for dt in (0, 5, 10, 15, 20):
            await self.step(dt)
        await self.step(24, down=(1,))
        self.assertTrue(self.ubuntu.lease.healthy)
        self.assertTrue(self.ubuntu.lease.allowed(self.cfg, self.base + 24))
        self.assertFalse(any(s.r.get("pulse/" + s.r.me)["following"] for s in self.hosts2))

    async def test_split_and_missing_votes_are_not_zero_or_authority(self):
        for dt in (0,5,10):
            await self.step(dt)
        s = self.mac
        for k in self.ids[2:]:
            s.r.rows.pop("pulse/"+k)
        with patch("time.time", return_value=self.base+11):
            status = s.status()
            self.assertEqual((status["ballots"],status["votes"],status["quorum"]),(2,2,3))
            self.assertEqual(status["phase"],"quorum")
            self.assertIsNone(status["owner"])
            self.assertFalse(status["serving"])
        # Legacy peers do not sign a renewal. A current majority cannot
        # authorize an operation whose deadline crosses the term boundary.
        await self.step(27)
        await self.step(35,alive={0,1})
        self.assertFalse(self.ubuntu.lease.allowed(self.cfg,self.base+42,8))

    async def test_slow_telegram_probe_does_not_block_voter_or_revive_old_health(self):
        s = self.mac
        entered = asyncio.Event()
        release = asyncio.Event()
        async def slow(*args):
            entered.set()
            await release.wait()
            return {"id":self.cfg["bot"]}
        with patch.object(s,"api",side_effect=slow):
            pending = asyncio.create_task(s.probe())
            try:
                await asyncio.wait_for(entered.wait(),2)
                await s.heartbeat()
                pulse = s.r.get("pulse/"+s.r.me)
                self.assertFalse(pulse["ok"])
                self.assertFalse(pending.done())
                s.retry_after = time.monotonic()+90
            finally:
                release.set()
                await pending
        self.assertFalse(s.lease.healthy)

    async def test_reserved_send_across_renewal_and_lost_reply_do_not_repeat(self):
        for dt in (0,5,10,20,28,35,38):
            await self.step(dt)
        s = self.ubuntu
        key = s.prefix(self.cfg)+"out/boundary"
        dest = dict(chat_id=-10)
        with patch("time.time",return_value=self.base+39):
            await s.deliver(self.cfg,key,dest,"fixture",None)
            self.assertEqual(s.receipt(key)["status"],"reserved")
        for dt in (41,44,48,51):
            await self.step(dt)
        with patch("time.time",return_value=self.base+52), patch.object(
                s,"api",new=AsyncMock(side_effect=TimeoutError)) as send:
            with self.assertRaises(TimeoutError):
                await s.deliver(self.cfg,key,dest,"fixture",None)
            await s.deliver(self.cfg,key,dest,"fixture",None)
            self.assertEqual(send.call_count,1)
            self.assertEqual(s.receipt(key)["status"],"unknown")

    async def test_messages(self):
        s=self.ubuntu
        cfg=self.cfg
        root=s.prefix(cfg)
        code=self.mac.change(dict(action="code",channel="studio"))["code"]
        await self.poll(turns=3)
        msg=dict(chat=dict(id=-10,type="supergroup",title="QA"),message_thread_id=7,
            text="/bind "+code,message_id=22)
        await s.incoming(cfg,dict(update_id=1,message=msg))
        binding=s.status()["binding"]
        self.assertEqual(binding["dest"]["message_thread_id"],7)
        self.assertFalse(s.routes(cfg))
        s.change(dict(action="confirm",binding=binding,outgoing=True,incoming=True))
        await s.incoming(cfg,dict(update_id=1,message=msg))
        self.assertFalse(s.status()["binding"])
        await self.poll(turns=4)
        self.assertEqual(self.mac.routes(cfg),s.routes(cfg))
        with patch.object(s,"live",return_value=True):
            msg.update(text="hello",photo=[dict(file_id="photo")])
            image=io.BytesIO()
            Image.new("RGB",(10,20)).save(image,"JPEG")
            encoded=base64.b64encode(image.getvalue()).decode()
            with patch.object(s,"api",new=AsyncMock(side_effect=[dict(file_path="photos/img.jpg"),encoded]*2)):
                for _ in range(2):
                    await s.incoming(cfg,dict(update_id=2,message=msg))
            with s.board.db() as db:
                rows=db.execute("SELECT doc FROM messages WHERE channel='studio'").fetchall()
                self.assertEqual(len(rows),1)
                self.assertEqual(json.loads(rows[0][0])["image"],encoded)
            with patch.object(s,"api",new=AsyncMock(return_value={"message_id":99})) as send:
                await s.outbound(cfg)
                send.assert_not_called()
                s.board.publish("studio","outbound",image=encoded)
                await s.outbound(cfg)
                send.assert_not_called()
                with patch.object(s,"committed",return_value=True):
                    await s.outbound(cfg)
                    await s.outbound(cfg)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[1],"sendPhoto")
                    s.board.publish("studio","second")
                    await s.outbound(cfg)
                    send.side_effect=TimeoutError
                    with self.assertRaises(TimeoutError):
                        await s.outbound(cfg)
                    await s.outbound(cfg)
                    self.assertEqual(send.call_count,2)
                    self.assertEqual(len(s.status()["uncertain"]),1)
        await self.poll(turns=4)
        self.assertEqual(self.mac.status()["uncertain"],s.status()["uncertain"])

    async def test_quorum_receipt(self):
        s=self.ubuntu
        key=s.prefix(self.cfg)+"cursor"
        s.r.put(key,77)
        for i in range(70):
            s.r.put(s.prefix(self.cfg)+"out/"+str(i),dict(status="sent"))
        self.assertFalse(s.committed(self.cfg,key))
        for dt in (0,5,10):
            await self.step(dt)
        with patch("time.time",return_value=self.base+10):
            self.assertTrue(s.committed(self.cfg,key))
            with patch.object(s,"api",new=AsyncMock(return_value=[])) as api:
                await s.poll(self.cfg)
                self.assertEqual(api.call_args.args[2]["offset"],77)

    async def test_poll_only_failure(self):
        s=self.ubuntu
        with patch.object(s,"live",return_value=True),patch.object(s,"api",new=AsyncMock(side_effect=TimeoutError)):
            for _ in range(3):
                await s.tick()
        self.assertFalse(s.lease.healthy)
        self.assertGreater(s.retry_after,time.monotonic())
        with patch.object(s, "api", new=AsyncMock(return_value={"id": self.cfg["bot"]})) as probe:
            with patch("time.time", return_value=time.time()+120):
                await s.probe()
            probe.assert_not_called()
            s.retry_after -= 91
            with patch("time.time", return_value=time.time()-120):
                await s.probe()
            probe.assert_awaited_once()

    async def test_panel(self):
        async with self.hosts["a"].browser() as ui:
            path="/manage/resident"
            result=await ui.get(path)
            self.assertEqual(result.status_code,200)
            self.assertTrue(result.json()["enabled"])
            self.assertNotIn(TOKEN,result.text)
            self.assertNotIn("boxes",result.text)
            self.assertEqual((await ui.post(path,json={"action":"stop"},headers={"origin":"https://other"})).status_code,403)
            self.assertEqual((await ui.post(path,json={"action":"stop"})).status_code,200)
            self.assertFalse(self.mac.config()["enabled"])

    async def test_telegram_cards(self):
        import telegram_cards as cards
        from types import SimpleNamespace
        import urllib.error
        s=self.ubuntu
        cfg=self.cfg
        node=s.board.room.identity["nodeId"]
        card=dict(type="task",node=node,device="a1",key="116",label="<Sona> · A1 · Pi 3")
        dest=dict(chat_id=-10,message_thread_id=3)
        key=s.prefix(cfg)+"out/qa"
        room=SimpleNamespace(identity={"nodeId":node,"name":"树莓派 3"},tail=SimpleNamespace(ip="100.80.1.2"))
        self.assertEqual(cards.remote(room,{"m":dict(node=node)}),"100.80.1.2")
        room.tail.ip="192.168.0.1"
        self.assertIsNone(cards.remote(room,{"m":dict(node=node)}))
        async def details(c,d,want):
            d.update(state="FINISH",slice={"seconds":3540,"grams":10.68},photo=b"photo")
        send=AsyncMock(return_value={"message_id":22})
        with patch.object(s,"live",return_value=True), patch.object(s,"committed",return_value=True), \
             patch.object(s,"api",send), patch.object(s,"card_details",details), \
             patch.object(cards,"remote",return_value="100.80.1.2"):
            for _ in range(3):
                await s.deliver(cfg,key,dest,"Mac · <b>test",None,card)
            send.assert_called_once()
            _,method,data,image=send.call_args.args
            self.assertEqual((method,image,data["message_thread_id"]),("sendPhoto",b"photo",3))
            for value in ("59 分钟","10.68 g","&lt;Sona&gt;","&lt;b&gt;test","已完成"):
                self.assertIn(value,data["caption"])
            rows=json.loads(data["reply_markup"])["inline_keyboard"]
            self.assertEqual(rows[0][0]["url"],f"http://127.0.0.1:8080/#task/{node}/116")
            self.assertEqual(rows[1][1]["url"],f"http://100.80.1.2:8080/#device/{node}/a1")
            send.side_effect=[urllib.error.HTTPError("",400,"",{},io.BytesIO(b"BUTTON_URL_INVALID")),{"message_id":23}]
            for _ in range(3):
                await s.deliver(cfg,key+"2",dest,"Mac",None,card)
            self.assertEqual(send.call_count,3)
            self.assertNotIn("reply_markup",send.call_args.args[2])
            send.side_effect=TimeoutError()
            await s.deliver(cfg,key+"3",dest,"Mac",None,card)
            with self.assertRaises(TimeoutError):
                await s.deliver(cfg,key+"3",dest,"Mac",None,card)
            await s.deliver(cfg,key+"3",dest,"Mac",None,card)
            self.assertEqual(send.call_count,4)
        material=dict(card,type="material",key="槽 1 / 2",label="槽 1 / 2 · PLA · 黑色")
        data=cards.render(material,"Mac",dict(remaining=70),None,False)
        self.assertIn("▰"*7+"▱"*3+"  70%",data["text"])
        url=json.loads(data["reply_markup"])["inline_keyboard"][0][0]["url"]
        self.assertEqual(json.loads(base64.urlsafe_b64decode(url.split("/")[-1]+"===")),[node,"a1",material["key"]])
        file=cards.render(dict(card,type="file",key="a"*64),"Mac",{},None,False)
        self.assertIn("#file/"+"a"*64,file["reply_markup"])

    async def test_batch_outbound(self):
        s=self.ubuntu
        cfg=self.cfg
        node=s.board.room.identity["nodeId"]
        binding=dict(dest=dict(chat_id=-10),outgoing=True,start=0)
        s.r.put(s.prefix(cfg)+"routes",{"studio":binding})
        for kind,key in [("task","139"),("material","slot"),("device",""),("file","f"*64)]:
            s.board.publish("studio",kind,card=dict(type=kind,key=key,label=kind,node=node,device="a1"))
        with patch.object(s,"live",return_value=True),patch.object(s,"committed",return_value=True), \
             patch.object(s,"api",new=AsyncMock(return_value={"message_id":22})) as send:
            for _ in range(10):
                await s.outbound(cfg)
            self.assertEqual(send.call_count,4)
            with s.board.db() as db:
                self.assertEqual(sum(json.loads(raw)["data"].get("status")=="sent"
                    for raw, in db.execute("SELECT document FROM services WHERE id LIKE '%/out/%'")),4)

    async def test_send_window_and_receipt(self):
        s=self.ubuntu
        cfg=self.cfg
        key=s.prefix(cfg)+"out/window"
        dest=dict(chat_id=-10)
        with patch.object(s,"live",side_effect=lambda cfg,seconds=0: seconds<15):
            await s.deliver(cfg,key,dest,"test",None)
            self.assertFalse(s.receipt(key))
        with patch.object(s,"live",return_value=True),patch.object(s,"committed",return_value=True):
            await s.deliver(cfg,key,dest,"test",None)
            with patch.object(s,"api",new=AsyncMock(side_effect=TimeoutError())) as send:
                with self.assertRaises(TimeoutError):
                    await s.deliver(cfg,key,dest,"test",None)
                self.assertEqual(s.receipt(key)["reason"],"TimeoutError")
                await s.deliver(cfg,key,dest,"test",None)
                send.assert_called_once()
        with patch.object(s,"live",side_effect=[True,False]),patch.object(tg,"request",return_value={"message_id":91}):
            self.assertEqual((await s.api(cfg,"sendMessage",{}))["message_id"],91)

    async def test_bot_wire(self):
        with patch("urllib.request.build_opener") as opener:
            response=opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value=b'{"ok":true,"result":{"message_id":31}}'
            self.assertEqual(tg.request(TOKEN,"sendPhoto",dict(chat_id=-10),b"test")["message_id"],31)
            req=opener.return_value.open.call_args.args[0]
            self.assertIn(b'name="photo"',req.data)
            self.assertNotIn(TOKEN.encode(),req.data)
