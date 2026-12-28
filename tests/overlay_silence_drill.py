"""Passive availability while a live, authenticated overlay goes silent.

Use --status-stream --rounds 0 --cold-only with the recovery drill's options.
Do not stimulate discovery with foreground requests until the path returns.
"""
import asyncio
import json
import sys
import time
import unittest

import overlay_recovery_drill as drill


class Quiet(drill.Drill):
    directly_reachable = "b"

    async def sample(self, seconds):
        start = time.monotonic()
        rows = []
        while time.monotonic() - start < seconds:
            rows.append((round(time.monotonic() - start, 3), self.client.can_edit()))
            await asyncio.sleep(.03)
        return rows

    async def measure(self, phase, limit=125):
        await super().measure(phase, limit)
        for name, silence in (("blackhole", True), ("closed", False)):
            steady = await self.sample(12)
            gaps = sum(not ok for _, ok in steady)
            print(json.dumps(dict(phase="healthy", gaps=gaps, samples=len(steady))), flush=True)
            if drill.args.check:
                self.assertEqual(gaps, 0)
            if silence:
                for flow in ("downstream", "upstream"):
                    await self.toxic("b", "timeout", flow, timeout=0)
            else:
                await self.enable("b", False)
            rows = await self.sample(17 if silence else 5)
            hidden = next((t for t, ok in rows if not ok), None)
            revivals = sum(not a[1] and b[1] for a, b in zip(rows, rows[1:]))
            print(json.dumps(dict(phase=name, hidden=hidden, revivals=revivals,
                                  samples=len(rows), duration=rows[-1][0])), flush=True)
            self.assertEqual(self.client.journal.position(), self.position)
            self.assertEqual(self.client.state.voters, self.seats)
            self.assertFalse(self.client.journal.pending())
            self.assertFalse(self.a.connected("c"))
            if drill.args.check:
                self.assertIsNotNone(hidden)
                self.assertLess(hidden, 6.75 if silence else 1.0)
                self.assertEqual(revivals, 0)
            self.started = time.monotonic()
            self.counts.clear()
            if silence:
                for flow in ("downstream", "upstream"):
                    (await self.admin.delete("/proxies/b/toxics/timeout" + flow)).raise_for_status()
            else:
                await self.enable("b", True)
            await super().measure("return-" + name, limit)


if __name__ == "__main__":
    if drill.args.rounds or not drill.args.cold_only or not drill.args.status_stream:
        drill.parser.error("use --rounds 0 --cold-only --status-stream")
    unittest.main(argv=[sys.argv[0]])
