"""Compare a deferred checkpoint with the real background scheduler.

Four isolated SQLite homes and the signed ASGI Mesh protocol. Only the
scheduler's quiet intervals are fast-forwarded, never a ballot or a timeout.
"""
import argparse
import asyncio
import json
import math
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

if __name__ != "__main__" or not __debug__:
    raise RuntimeError("Run as a standalone drill with assertions enabled")
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, default=Path.cwd())
parser.add_argument("--events", type=int, default=18533)
parser.add_argument("--background", action="store_true")
args = parser.parse_args()
assert 128 < args.events < 100000
sys.path[:0] = [str(args.source.resolve()), str(args.source.resolve() / "tests")]
import studio_center
from studio_consensus import Journal
from studio_event_fixture import make_events
from test_studio_center import Lab


def report(stage, **fields):
    print(json.dumps(dict(stage=stage, **fields)), flush=True)


class Scale(Lab):
    async def test_prefix(self):
        asyncio.get_running_loop().set_debug(False)
        self.assertEqual(Path(studio_center.__file__).resolve().parent, args.source.resolve())
        clients = await self.start("abcd")
        writer, = [s for s in clients if s.me not in s.state.voters]
        leader = next(s for s in clients if s.me in s.state.voters)
        assert len(leader.state.voters) == 3
        voters, epoch, initial = leader.state.voters.copy(), leader.state.epoch, leader.state.slot
        uid, rows = make_events(writer, args.events)
        for c in clients:
            if c is not writer:
                for i in range(0, len(rows), 128):
                    c.journal.events.ingest(rows[i:i+128], witness=writer.me)
        assert len({s.journal.events.digest() for s in clients}) == 1
        report("ready", events=args.events, background=args.background, voters=len(voters), hosts=len(clients))
        volume = {}

        def observe(request):
            async def counted(pk, path, limit, **kw):
                raw = kw.get("body")
                if raw and path == studio_center.store.RPC:
                    stage = json.loads(raw)["purpose"]
                    metric = volume.setdefault(stage, dict(calls=0, bytes=0))
                    metric["bytes"] += len(raw)
                    metric["calls"] += 1
                return await request(pk, path, limit, **kw)
            return counted

        def pulse():
            for s in clients:
                room = s.room
                room.last = time.monotonic()
                for pk in room.reachable:
                    if isinstance(room.reachable[pk], float):
                        room.reachable[pk] = room.last

        for c in clients:
            self.enterContext(patch.object(c.room, "file_request", observe(c.room.file_request)))
        cycles = []
        if args.background:
            import studio_checkpoint as scheduler
            clock = self.enterContext(patch.object(scheduler, "time")).monotonic
            clock.return_value = time.monotonic() + scheduler.STARTUP + 1
            pulse()
            await leader.sync(background=True)
            clock.return_value += scheduler.SETTLE + 1
            while len(leader.journal.events.sorted) >= 128:
                pulse()
                before = leader.state.slot
                start = time.monotonic()
                await leader.sync(background=True)
                await leader.running["Checkpoint"]
                cycles.append(time.monotonic() - start)
                assert leader.state.slot == before + 1
                assert not leader.journal.pending()
                clock.return_value += scheduler.INTERVAL + .1
                if len(cycles) % 25 == 0:
                    report("progress", pages=len(cycles), elapsed=round(sum(cycles), 3))
            report("background", **leader.checkpoints.stats, elapsed=round(sum(cycles), 4),
                   p95=round(sorted(cycles)[math.ceil(.95 * len(cycles))-1], 4), max=round(max(cycles), 4))
        # Include the final required checkpoint on a nonvoter, including all
        # votes and broadcasts. No write to a print plan is ever generated.
        pulse()
        remaining = len(writer.journal.events.sorted)
        propose = writer.journal.propose

        async def observe_page(*a, **kw):
            pulse()
            return await propose(*a, **kw)

        start = time.monotonic()
        with patch.object(writer.journal, "propose", observe_page):
            await writer.checkpoint()
        elapsed = time.monotonic() - start
        report("foreground", events=remaining, pages=writer.state.slot-initial-len(cycles),
               elapsed=round(elapsed, 4), volume=volume)
        assert len({s.journal.events.digest() for s in clients}) == 1
        for s in clients:
            assert s.state.voters == voters and s.state.epoch == epoch and not s.state.attempts
            assert s.state.slot == initial + math.ceil(args.events/128)
            assert not s.journal.events.sorted and not list(s.vault.items("events"))
            assert s.state.records[uid]["revision"] == args.events
        start = time.monotonic()
        reopened = Journal(writer.vault, writer.channel.signer, writer.log)
        assert reopened.events.digest() == writer.journal.events.digest()
        assert reopened.events.project().records == writer.state.records
        report("replay", elapsed=round(time.monotonic()-start, 4), allAligned=True,
               pinned=sum(h[0] for h in reopened.state.pinned.values()),
               logBytes=writer.vault.db.execute("SELECT SUM(length(value)) FROM records WHERE scope='log'").fetchone()[0])


unittest.main(argv=[sys.argv[0]])
