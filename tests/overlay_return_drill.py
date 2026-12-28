"""Fixed outage durations, two remote signatures reached through one gateway.

The overlay gateway drill owns the loopback namespace, clock refresh, three
independent voting identities and the per-barrier signature counter. Hold times
start at the channel cut, never at a version-specific health observation.
"""
import asyncio
import json
import sys
import time
import unittest

import overlay_gateway_drill as gateway
from overlay_recovery_drill import Unavailable, args


class Return(gateway.Gateway):
    async def measure(self, phase, limit=120):
        await super().measure(phase, limit)
        for span in (1, 3, 5, 8, 2, 6, 1.5, 4):
            await asyncio.sleep(.5)
            self.assertTrue(self.client.can_edit())
            await self.enable("b", False)
            started = time.monotonic()
            samples = []
            rejected = None

            async def read():
                nonlocal rejected
                with self.assertRaises(Unavailable):
                    await self.client.barrier()
                rejected = time.monotonic() - started
                samples.append((rejected, self.client.can_edit()))

            async def record():
                while True:
                    samples.append((time.monotonic() - started, self.client.can_edit()))
                    await asyncio.sleep(.025)
            sampler = asyncio.create_task(record())
            fresh = asyncio.create_task(read())
            try:
                await asyncio.sleep(span)
                self.assertFalse(self.a.connected("c") or self.a.connected("d"))
                if fresh.done():
                    await fresh
                samples.append((time.monotonic() - started, self.client.can_edit()))
                self.assertEqual(self.client.journal.position(), self.position)
            finally:
                sampler.cancel()
                fresh.cancel()
                await asyncio.gather(sampler, fresh, return_exceptions=True)
                if not fresh.cancelled():
                    fresh.result()
            actual = time.monotonic() - started
            self.counts.clear()
            self.started = time.monotonic()
            await self.enable("b", True)
            async with asyncio.timeout(limit):
                while not self.client.can_edit():
                    await asyncio.sleep(.02)
                hint = self.time()
                attempts = 0
                while True:
                    attempts += 1
                    try:
                        await self.client.barrier()
                        break
                    except Unavailable:
                        await asyncio.sleep(.08)
            first = self.time()
            self.assertEqual(self.client.state.voters, self.seats)
            self.assertEqual(self.client.journal.position(), self.position)
            self.assertFalse(self.client.journal.pending())
            hidden = next((round(t, 3) for t, ok in samples if not ok), None)
            print(json.dumps(dict(phase="restore", cut=span, actual=round(actual, 3), hidden=hidden,
                                  rejected=round(rejected, 3) if rejected is not None else None,
                                  stale=sum(ok for _, ok in samples), samples=len(samples),
                                  hint=hint, attempts=attempts, barrier=first, tls=self.counts["b-tls"])), flush=True)
            if args.check:
                # A blackholed dial may not yet have signalled loss. Once
                # the signed barrier reports failure the hint must be gone
                # in that same turn and stay gone until the path returns.
                if span > 3.2:
                    self.assertIsNotNone(rejected)
                if rejected is not None:
                    self.assertIsNotNone(hidden)
                    self.assertLessEqual(hidden, rejected + .001)
                    self.assertFalse(any(ok for t, ok in samples if t >= rejected))
                self.assertLess(first, 8)
                self.assertEqual(attempts, 1)


if __name__ == "__main__":
    if args.rounds or not args.cold_only:
        raise SystemExit("use --rounds 0 --cold-only")
    unittest.main(argv=[sys.argv[0]])
