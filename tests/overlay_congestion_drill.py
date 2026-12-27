"""Probe two remote votes while a slow offer occupies the first-hop TLS session.

Run with --rounds 0 --cold-only --dial 10 --latency 350 --jitter 80 --rate 14.
The gateway fixture counts different authenticated voters for every barrier.
"""
import asyncio
import json
import sys
import time
import unittest
from unittest.mock import patch

import overlay_gateway_drill as gateway
from overlay_recovery_drill import args, Unavailable


class Congestion(gateway.Gateway):
    async def measure(self, phase, limit=90):
        await super().measure(phase, limit)
        route = self.a.background["b"][3]
        calls = self.counts["b-tls"]
        results = []
        entered = asyncio.Event()
        release = asyncio.Event()
        receive = self.b.center.receive

        async def pause_once(who, purpose, value):
            if purpose == "offer" and not entered.is_set():
                entered.set()
                await release.wait()
            return await receive(who, purpose, value)

        def mark(**kwargs):
            print(json.dumps(dict(time=self.time(), **kwargs)), flush=True)

        async def check():
            start = time.monotonic()
            try:
                await self.client.barrier()
                ok = True
            except Unavailable:
                ok = False
            elapsed = round(time.monotonic()-start, 3)
            self.assertLess(elapsed, 3.5)
            self.assertEqual(self.client.journal.position(), self.position)
            self.assertEqual(self.client.state.voters, self.seats)
            self.assertFalse(self.client.journal.pending())
            results.append(ok)
            mark(phase="read", n=len(results), ok=ok, seconds=elapsed, hint=self.client.can_edit(),
                 held=entered.is_set() and not release.is_set(), tls=self.counts["b-tls"]-calls)
        # Hold the next direct offer while serving both the direct and forwarded probes.
        with patch.object(self.b.center, "receive", pause_once):
            self.client.wake.set()
            try:
                await asyncio.wait_for(entered.wait(), 24)
                await check()
            finally:
                release.set()
            for _ in range(9):
                await asyncio.sleep(2.5)
                await check()
        mark(phase="summary", ok=sum(results), n=len(results), whileHeld=results[0],
             tls=self.counts["b-tls"]-calls, h2=route.http2, stats=route.report())
        if args.check:
            self.assertTrue(results[0])
            self.assertGreaterEqual(sum(results), 9)
            self.assertLessEqual(self.counts["b-tls"] - calls, 10)


if __name__ == "__main__":
    if args.rounds or not args.cold_only or args.watch_switch or args.stall_read:
        raise SystemExit("use --rounds 0 --cold-only")
    unittest.main(argv=[sys.argv[0]])
