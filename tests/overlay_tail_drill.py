"""Signed foreground observations, isolated reply delays and short network cuts.

Use --rounds 0 --cold-only --dial 0 --latency 120 --jitter 20 --rate 24.
All real sockets are loopback. A held answer is a sealed reply, never a
stored vote for another read. No selective loss is applied to background work.
"""
import asyncio
from contextvars import ContextVar
import json
import sys
import time
import unittest
from unittest.mock import patch

import overlay_recovery_drill as drill
import studio_store


class Tails(drill.Drill):
    directly_reachable = "b"

    async def measure(self, phase, limit=100):
        await super().measure(phase, limit)
        host = self.b.center
        exchange, send = host.exchange, self.a.file_request
        received = set()
        pauses = {}
        current = ContextVar("foreground", default=None)
        delays = (0, 0, 1.7, 0, 2.1, 0, 0, 3.5, 0, 1.6, 0, 0, 1.9, 0, 3.2, 0)
        seen = set()

        async def hold(request):
            packet = json.loads(await request.body())
            res = await exchange(request)
            nonce = packet.get("nonce")
            if nonce in pauses:
                received.add(nonce)
                await asyncio.sleep(pauses[nonce])
            return res

        async def track(pk, path, *args, **kwargs):
            read = current.get()
            if read is not None and pk == "b" and path == studio_store.RPC:
                packet = json.loads(kwargs["body"])
                self.assertEqual(packet["purpose"], "probe")
                nonce = packet["nonce"]
                self.assertNotIn(nonce, seen)
                seen.add(nonce)
                if not read["sent"] and read["delay"]:
                    pauses[nonce] = read["delay"]
                read["sent"].append(nonce)
                result = await send(pk, path, *args, **kwargs)
                read["arrivals"].append(nonce)
                return result
            return await send(pk, path, *args, **kwargs)

        samples = []
        with patch.object(host, "exchange", hold), patch.object(self.a, "file_request", track):
            for i, pause in enumerate(delays):
                await asyncio.sleep(.35)
                read = dict(delay=pause, sent=[], arrivals=[])
                token = current.set(read)
                before = self.counts["b-tls"]
                start = time.monotonic()
                try:
                    await self.client.barrier()
                    ok = True
                except drill.Unavailable:
                    ok = False
                finally:
                    current.reset(token)
                elapsed = time.monotonic() - start
                self.assertLess(elapsed, 3.55)
                self.assertIn(len(read["sent"]), (1, 2))
                self.assertEqual(self.client.journal.position(), self.position)
                self.assertEqual(self.client.state.voters, self.seats)
                self.assertFalse(self.a.connected("c"))
                if pause:
                    self.assertIn(read["sent"][0], received)
                if ok:
                    self.assertTrue(read["arrivals"])
                samples.append(dict(phase="sample", n=i, seconds=round(elapsed, 4), ok=ok, held=pause,
                                    probes=len(read["sent"]), tls=self.counts["b-tls"]-before,
                                    backupFirst=bool(ok and read["arrivals"][0] != read["sent"][0])))
                print(json.dumps(samples[-1]), flush=True)
        if drill.args.check:
            self.assertTrue(all(r["ok"] for r in samples))
            self.assertTrue(all(r["probes"] == 1 for r in samples if not r["held"]))
            self.assertGreaterEqual(sum(r["backupFirst"] for r in samples), 5)

        for hold_time in (.3, 1.5, 3, 5, 8):
            await self.client.barrier()
            start = time.monotonic()
            await self.enable("b", False)
            with self.assertRaises(drill.Unavailable):
                await self.client.barrier()
            rejected = time.monotonic() - start
            after = self.client.can_edit()
            async with asyncio.timeout(18):
                while self.client.can_edit():
                    await asyncio.sleep(.02)
            hidden = time.monotonic() - start
            self.assertFalse(self.client.can_edit())
            steps = 0
            while time.monotonic() < start + hold_time:
                self.assertFalse(self.client.can_edit())
                await asyncio.sleep(.05)
                steps += 1
            start = time.monotonic()
            await self.enable("b", True)
            async with asyncio.timeout(45):
                while not self.client.can_edit():
                    await asyncio.sleep(.02)
                observed = time.monotonic() - start
                await self.client.barrier()
            verified = time.monotonic() - start
            print(json.dumps(dict(phase="cut", minimum=hold_time, rejected=round(rejected, 4),
                                  staleAfterFailure=after, hidden=round(hidden, 4), samples=steps,
                                  hint=round(observed, 4), fresh=round(verified, 4))), flush=True)
            self.assertEqual(self.client.state.voters, self.seats)
            self.assertEqual(self.client.journal.position(), self.position)
            if drill.args.check:
                self.assertFalse(after)


if __name__ == "__main__":
    if drill.args.rounds or not drill.args.cold_only:
        drill.parser.error("use --rounds 0 --cold-only")
    unittest.main(argv=[sys.argv[0]])
