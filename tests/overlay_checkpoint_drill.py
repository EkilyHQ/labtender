"""Reboot behind three voters. Only two are reachable.

Exercise real encrypted responses, including a partially cached checkpoint,
then change the business frontier without changing the voter set. Use the
same driver on both releases with --rounds 0 --cold-only. With --cut-page
break both real sockets while a second large decision is in flight.
"""
import argparse
import asyncio
from contextvars import ContextVar
import json
import sys
import time
import unittest
from unittest.mock import patch

options = argparse.ArgumentParser(add_help=False)
options.add_argument("--cut-page", action="store_true")
extra, sys.argv[1:] = options.parse_known_args()

import overlay_recovery_drill as drill
from studio_event_fixture import make_events
import studio_members as sm
import studio_store as store
from studio_consensus import Journal


class Lagging(drill.Drill):
    voters = "bcd"

    async def test_recovery(self):
        asyncio.get_running_loop().set_debug(False)
        a, b, c, d = await self.start("abcd")
        self.seats = sorted([b.me, c.me, d.me])
        await a.submit("council", dict(voters=self.seats, automatic=False))
        await self.converge("abcd")
        self.position = a.journal.position()
        self.assertNotIn(a.me, self.seats)
        _, first = make_events(b, 34, key=10, pad=915)
        _, second = make_events(c, 33, key=11, pad=915)
        b.journal.events.ingest(second, witness=c.me)
        c.journal.events.ingest(first, witness=b.me)
        events = b.journal.events.sorted
        d.journal.events.ingest(events, witness=b.me)
        a.journal.events.ingest(events[:61], witness=b.me)
        original = b.call

        async def skip(who, *args, **kwargs):
            if who != a.me:
                return await original(who, *args, **kwargs)

        with patch.object(b, "call", skip):
            await b.checkpoint()
        self.assertEqual(a.journal.position(), self.position)
        target = b.journal.position()
        self.assertEqual(target[0], self.position[0] + 1)
        self.assertTrue(all(x.journal.position() == target for x in (b, c, d)))
        first = target
        in_flight = asyncio.Event()
        if extra.cut_page:
            _, another = make_events(b, 66, key=14, pad=915)
            for remote in c, d:
                remote.journal.events.ingest(another, witness=b.me)
            with patch.object(b, "call", skip):
                await b.checkpoint()
            target = b.journal.position()
            self.assertEqual(first[0] + 1, target[0])
            self.assertEqual(a.journal.position(), self.position)
            self.assertTrue(all(x.journal.position() == target for x in (b, c, d)))
        _, more = make_events(b, 32, key=12, pad=915)
        c.journal.events.ingest(more, witness=b.me)
        expected = b.journal.events.heads.copy()
        frontier = b.journal.events.frontier()
        self.assertTrue(all(x.state.streams for x in (a, b, c, d)))
        self.assertEqual(expected, c.journal.events.heads)
        _, local = make_events(a, 1, key=13, pad=70)
        full = b.journal.page(self.position)
        size = len(sm.canonical(full))
        self.assertEqual(full["rows"][0]["value"]["data"]["pages"], events)
        self.servers = {key: drill.port() for key in "bc"}
        self.incoming = set()
        await self.proxies()
        self.routes()
        self.workers = []
        pages, transactions = [], []
        ballots = ContextVar("ballots", default=None)
        original_packet = store.Channel.packet

        def sent(channel, to, purpose, value, reply=""):
            packet, nonce = original_packet(channel, to, purpose, value, reply=reply)
            if reply and purpose in ("page", "data-page"):
                answer = store.unpack_page(value) if "zlib" in value else value
                data = answer["rows"][0]["value"]["data"] if purpose == "page" else answer
                if purpose == "page" and len(data.get("pages", [])) == 66:
                    in_flight.set()
                pages.append(dict(type=purpose, bytes=len(packet), compressed="zlib" in value,
                                  events=len(data.get("pages", data.get("tail", []))),
                                  referenced="pageRef" in data))
            return packet, nonce

        self.enterContext(patch.object(store.Channel, "packet", sent))
        for key in "bc":
            await self.serve(key)
            room = self.hosts[key].room
            fn = room.advertisement
            room.advertisement = lambda scope, publish=fn: dict(publish(scope), timestamp=time.time())
        a.disconnect()
        clock = asyncio.create_task(self.refresh())
        try:
            await self.start_client()
            if extra.cut_page:
                await asyncio.wait_for(in_flight.wait(), 105)
                cut = self.time()
                await asyncio.gather(*(self.enable(k, False) for k in "bc"))
                self.assertEqual(self.client.journal.position(), first)
                await self.stop_client()
                self.position = first
                await self.start_client()
                self.assertIn(local[0], self.client.journal.events.sorted)
                with self.assertRaises(drill.Unavailable):
                    await self.client.barrier()
                await asyncio.sleep(3)
                self.assertEqual(self.client.journal.position(), first)
                self.assertFalse(self.client.can_edit())
                print(json.dumps(dict(phase="cut", after=cut, durable=1, offline=self.time(),
                                      reread=True, rejected=True)), flush=True)
                self.started = time.monotonic()
                await asyncio.gather(*(self.enable(k, True) for k in "bc"))
            self.position = target
            call = self.client.call
            verify = self.client.barrier

            async def counted(who, purpose, body, **options):
                result = await call(who, purpose, body, **options)
                if (purpose == "probe" and ballots.get() is not None and result
                        and result.get("position") == target and result.get("epoch") == self.client.state.epoch):
                    ballots.get().add(who)
                return result

            async def barrier():
                votes = set()
                flag = ballots.set(votes)
                try:
                    result = await verify()
                    self.assertEqual(votes, {b.me, c.me})
                    transactions.append(len(votes))
                    return result
                finally:
                    ballots.reset(flag)

            self.client.call = counted
            self.client.barrier = barrier
            live = await self.until(lambda: self.a.connected("b"), 90)
            caught = await self.until(lambda: self.client.journal.position() == target, 100)
            result = await self.measure("repaired")
            journal = self.client.journal
            data = await self.until(lambda: all(journal.events.heads.get(k) == v for k, v in expected.items()), 90)
            self.assertIn(local[0], journal.events.sorted)
            self.assertEqual([d for d in journal.events.sorted if d["by"] == b.me], more)
            for k in frontier:
                self.assertEqual(journal.events.frontier()[k], frontier[k])
            self.assertEqual(transactions, [2])
            self.assertFalse(self.client.state.attempts or self.client.journal.pending())
            again = Journal(self.client.vault, self.client.channel.signer, self.client.log)
            self.assertEqual(again.position(), target)
            self.assertEqual(again.events.digest(), journal.events.digest())
            self.assertIn(local[0], again.events.sorted)
            print(json.dumps(dict(phase="checkpoint", live=live, log=caught, majority=result["barrier"],
                                  data=data, fullBytes=size, wire=pages, voters=2,
                                  incoming=sum(frontier.values()), localPreserved=True)), flush=True)
            if drill.args.check:
                compact = [p for p in pages if p["type"] == "page"]
                self.assertTrue(compact and compact[0]["referenced"] and compact[0]["events"] == 6
                                and compact[0]["bytes"] < size // 10)
                if extra.cut_page:
                    self.assertGreaterEqual(len(compact), 3)
                    self.assertTrue(all(p["events"] == 66 and p["compressed"] for p in compact[1:]))
                else:
                    self.assertEqual(len(compact), 1)
                self.assertTrue(any(p["type"] == "data-page" and p["compressed"] for p in pages))
                transfer = 35 / drill.args.rate if drill.args.rate and extra.cut_page else 0
                self.assertLess(caught - live, max(12, drill.args.dial + 8) + transfer)
        finally:
            await self.stop_client()
            if self.incoming:
                await asyncio.wait_for(asyncio.gather(*self.incoming), 4)
            clock.cancel()
            await asyncio.gather(clock, return_exceptions=True)


if __name__ == "__main__":
    if drill.args.rounds or not drill.args.cold_only or drill.args.watch_switch or drill.args.stall_read:
        raise SystemExit("use --rounds 0 --cold-only")
    unittest.main(argv=[sys.argv[0]])
