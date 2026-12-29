"""Reconnect through the same address with delayed or orphaned TCP sessions.

Requires the real Toxiproxy drill and --status-stream --rounds 0 --cold-only.
In the 'stuck' profile the old TCP connections never recover. Only a new dial
can reach the online member. No artificial network-change notification.
"""
import asyncio
import json
import os
import time
import unittest
from contextvars import ContextVar

import overlay_recovery_drill as drill


class Outage(drill.Drill):
    directly_reachable = "b"

    async def start_client(self):
        await super().start_client()
        await self.a.views.start()
        parent = ContextVar("foreground", default=None)
        original, barrier = self.client.call, self.client.barrier
        remote = self.b.center.me

        async def observe(who, method, *args, **kwargs):
            result = await original(who, method, *args, **kwargs)
            replies = parent.get()
            if replies is not None and method == "probe" and result and result.get("position") == self.position:
                self.assertEqual(result.get("epoch"), self.client.state.epoch)
                replies.add(who)
            return result

        async def verify():
            replies = set()
            token = parent.set(replies)
            try:
                result = await barrier()
                self.assertEqual(replies, {remote})
                self.assertIn(self.client.me, self.seats)
                self.assertIn(remote, self.seats)
                self.assertFalse(self.a.connected("c"))
                return result
            finally:
                parent.reset(token)

        self.client.call, self.client.barrier = observe, verify

    async def stop_client(self):
        await super().stop_client()
        await self.a.views.close()

    async def measure(self, phase, limit=120):
        await super().measure(phase, limit)
        mode = os.getenv("LABTENDER_DRILL_OUTAGE", "closed")
        # Test real elapsed time beyond each accelerated search interval.
        profiles = {"closed": (1, 2.5, 4, 8, 12, 34), "stuck": (2, 5, 11, 32),
                    "extended": (75, 195), "loss": (12, 32), "orphan": (6, 25, 49, 63),
                    "black": (12, 44, 70), "boot": (9, 24, 68), "boot-stuck": (6, 23, 49),
                    "boot-bare": (3, 14, 34), "boot-reset": (4, 7, 11),
                    "long-boot": (210,), "long-return": (623,)}
        self.assertIn(mode, profiles)
        for hold in profiles[mode]:
            await asyncio.sleep(.8)
            await self.client.barrier()
            self.assertTrue(self.client.can_edit())
            self.counts.clear()
            self.blocked.clear()
            boot = mode.startswith("boot") or mode == "long-boot"
            expected = {row["id"] for row in self.a.devices(dashboard=True)}
            self.assertTrue(expected)
            if boot:
                await self.stop_client()
                if mode == "boot-bare":
                    self.a.links["b"].pop("overlayTLS", None)
                    self.a.persist(self.a.path, self.a.state)
            self.use_old_link = mode in ("stuck", "orphan", "black", "boot-stuck", "boot-bare",
                                         "boot-reset", "long-boot", "long-return")
            start = time.monotonic()
            if mode in ("loss", "black"):
                for flow in ("upstream", "downstream"):
                    await self.toxic("b", "timeout", flow, timeout=0)
            else:
                await self.enable("b", False)
            if boot:
                await self.start_client()
                self.assertFalse(self.a.quality)
            hidden = None
            while time.monotonic() - start < hold:
                # The original socket stays in TLS. Before the link comes
                # back, the next network actively refuses new TCP sockets.
                if mode == "boot-reset" and time.monotonic() - start >= 1.5:
                    self.assertTrue(self.blocked.is_set())
                    self.use_old_link = False
                if not self.client.can_edit():
                    if hidden is None:
                        hidden = round(time.monotonic() - start, 3)
                else:
                    self.assertIsNone(hidden)
                await asyncio.sleep(.03)
            self.assertIsNotNone(hidden)
            if self.use_old_link:
                self.assertTrue(self.blocked.is_set())
            if drill.args.check and mode == "boot-reset":
                self.assertGreater(self.counts["b-tls"], 0)
            rows = self.a.devices(dashboard=True)
            self.assertEqual(expected, {row["id"] for row in rows})
            if boot or hold >= 32:
                self.assertFalse(self.a.connected("b") or any(row.get("online") for row in rows))
            attempts = dict(self.counts)
            self.counts.clear()
            self.started = time.monotonic()
            self.use_old_link = False
            if mode in ("loss", "black"):
                for flow in ("downstream", "upstream"):
                    (await self.admin.delete("/proxies/b/toxics/timeout" + flow)).raise_for_status()
            else:
                await self.enable("b", True)
            print(json.dumps(dict(phase="cut", hidden=hidden, hold=hold, kind=mode,
                                  retained=len(rows), dials=attempts)), flush=True)
            result = await super().measure(f"back{hold}", limit)
            self.assertTrue(self.a.connected("b"))
            self.assertFalse(self.client.journal.pending())
            if drill.args.check and mode not in ("closed", "loss"):
                self.assertLess(result["barrier"], 12 + 2 * drill.args.dial)


if __name__ == "__main__":
    if drill.args.rounds or not drill.args.cold_only or not drill.args.status_stream:
        drill.parser.error("use --rounds 0 --cold-only --status-stream")
    unittest.main(argv=[drill.sys.argv[0]])
