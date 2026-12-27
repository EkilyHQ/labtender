"""Reboot a non-voter that can reach three voters only through one first hop.

The client uses the real overlay, TLS and Toxiproxy. Internal links and the
gateway's reverse directory poll use the in-process ASGI membership fixture.
"""
import asyncio
from contextvars import ContextVar
import json
import sys
import time
import unittest

import overlay_recovery_drill as drill
from studio_mesh import Route


class Gateway(drill.Drill):
    voters = "bcd"
    directly_reachable = "b"
    setup_budget = 12  # the first bilateral directory exchange must also finish

    async def behind(self):
        for key in self.voters:
            for other in self.voters:
                if key != other:
                    await self.hosts[key].room.pull(other)

    async def start_client(self):
        await super().start_client()
        for key in self.voters:
            self.wire(key, "abcd" if key == "b" else self.voters)
        await self.behind()
        self.assertTrue(self.b.connected("c") and self.b.connected("d"))
        # Only count signature-checked probes in this foreground call tree.
        # Surveys, borrowed hints and retries from another round do not count.
        replies = ContextVar("replies", default=None)
        call, verify = self.client.call, self.client.barrier

        async def counted(who, method, body, *args, **options):
            result = await call(who, method, body, *args, **options)
            seen = replies.get()
            if seen is not None and method == "probe" and result and result.get("position") == self.position:
                target = self.a.replica_target(self.client.peer(who))
                self.assertTrue(target == "b" or isinstance(target, Route) and self.a.studio.gateway(target) == "b")
                seen.add(who)
            return result

        async def barrier():
            fresh = set()
            token = replies.set(fresh)
            start = time.monotonic()
            try:
                result = await verify()
                self.assertGreaterEqual(len(fresh), 2)
                self.assertLessEqual(fresh, set(self.seats))
                self.assertFalse(self.a.connected("c") or self.a.connected("d"))
                print(json.dumps(dict(phase="proof", voters=len(fresh), via=len(fresh - {self.b.center.me}),
                                      duration=round(time.monotonic() - start, 3))), flush=True)
                return result
            finally:
                replies.reset(token)

        self.client.call = counted
        self.client.barrier = barrier

    async def refresh(self):
        while True:
            for key in "abcd":
                self.hosts[key].room.last = time.monotonic()
            if self.workers and not self.b.paused and self.b.visible.get("c"):
                if self.a.connected("b"):
                    # Only B's signed return poll needs the fixture's reverse route.
                    room = self.a
                    prior = room.tail_peers
                    room.tail_peers = {"b": self.hosts["b"].host}
                    try:
                        await self.b.pull("a")
                    finally:
                        room.tail_peers = prior
                await self.behind()
            await asyncio.sleep(1.5)

    async def test_recovery(self):
        asyncio.get_running_loop().set_debug(False)
        if drill.args.check:
            self.enterContext(self.assertNoLogs("uvicorn.error", level="ERROR"))
        client, b, c, d = await self.start("abcd")
        self.seats = sorted((b.me, c.me, d.me))
        await client.submit("council", dict(voters=self.seats, automatic=False))
        await self.converge("abcd")
        self.assertEqual(client.state.voters, self.seats)
        self.assertNotIn(client.me, self.seats)
        self.position = client.journal.position()
        self.assertTrue(all(n.journal.position() == self.position for n in (b, c, d)))
        self.servers = {k: drill.port() for k in "bc"}
        self.incoming = set()
        await self.proxies()
        self.routes()
        self.workers = []
        await self.serve("b")
        publish = self.b.advertisement
        self.b.advertisement = lambda scope: dict(publish(scope), timestamp=time.time())
        client.disconnect()
        clock = asyncio.create_task(self.refresh())
        try:
            for n in range(1 + drill.args.rounds):
                if n:
                    await self.stop_client()
                await self.start_client()
                await self.measure("restart" + str(n) if n else "first")
                for key in "cd":
                    self.assertIsInstance(self.a.replica_target(key), Route)
                self.assertTrue(self.a.visible["b"].direct and self.b.connected("a"))
                if clock.done():
                    await clock
            if not drill.args.cold_only:
                await self.outage()
                await self.switch(keep_overlay=True)
            if drill.args.watch_switch:
                await self.watched_switch()
        finally:
            await self.stop_client()
            clock.cancel()
            result, = await asyncio.gather(clock, return_exceptions=True)
            if not isinstance(result, asyncio.CancelledError):
                raise result


if __name__ == "__main__":
    if drill.args.stall_read:
        drill.parser.error("--stall-read requires overlay_recovery_drill.py")
    unittest.main(argv=[sys.argv[0]])
