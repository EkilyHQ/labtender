"""Opportunistic certification of existing business events. No new log format."""
import asyncio
from contextlib import contextmanager
from functools import wraps
import hashlib
import time

import mesh_http
import studio_events as events
import studio_members as sm
from studio_plans import majority, require

STARTUP = 60
SETTLE = 15
INTERVAL = 5
QUIET = 5
TAIL_AGE = 15 * 60
PAGE_BYTES = 256 * 1024
FAST = 1.0
BACKOFF = 30


def foreground(fn):
    @wraps(fn)
    async def run(center, *args, **kwargs):
        with center.checkpoints.busy():
            return await fn(center, *args, **kwargs)
    return run


class Checkpoints:
    """Scheduling hints never replace a promise, vote or verified decision."""

    def __init__(self, center):
        self.c = center
        self.born = time.monotonic()
        self.next = self.born + STARTUP
        self.foreground = 0
        self.preparing = set()
        self.sponsor = self.first = None
        self.lagging = None
        self.since = self.stable = self.born
        self.eligible_until = 0
        self.source = None
        self.stats = dict(rounds=0, committed=0, events=0, references=0, acceptsByRef=0, expanded=0)

    @contextmanager
    def busy(self):
        self.foreground += 1
        self.defer()
        try:
            yield
        finally:
            self.foreground -= 1
            self.defer()

    def defer(self):
        self.next = max(self.next, time.monotonic() + QUIET)
        # A promise alone cannot choose a value. Interrupt a slow prepare,
        # never an accept or delivery of an already certified decision.
        for task in self.preparing:
            task.cancel()

    def preview(self):
        # Streams replaces the list on ingest and on certification. Never
        # reconstruct a proof from an earlier list after an out-of-order insert.
        rows = self.c.journal.events.sorted
        if rows is not self.source:
            self.source = rows
            self.batch, self.size = events.sized_page(rows)
            self.digest = sm.digest(self.batch) if self.batch else None
        return self.batch, self.size, self.digest

    def hint(self):
        c = self.c
        _, _, digest = self.preview()
        return dict(prefix=digest, candidate=bool(digest and c.me in c.state.voters
                    and time.monotonic() < self.eligible_until and not self.foreground))

    @staticmethod
    def known(batch):
        # A writer's last signed event commits to its entire chain back to
        # this request's certified position. An unrelated local write should
        # not force another writer's events back onto a slow link.
        heads = {d["by"]: d for d in batch}
        return {who: [doc["seq"], sm.digest(doc)] for who, doc in heads.items()}

    def expand(self, ballot, *, requested=None):
        """A hash hit saves a transfer, never a signature or quorum check."""
        cmd = ballot["value"]
        if cmd["kind"] != "pin" or "pageRef" not in cmd["data"]:
            return ballot
        # Only page reads can name the immutable batch held by this request.
        # Live accepts and commits always check the current, complete prefix.
        batch, _, digest = requested if requested is not None else self.preview()
        data = cmd["data"]
        require(batch and data["pageRef"] == digest)
        if requested is not None and "tail" in data:
            authors, tail = data["authors"], data["tail"]
            require(set(data) == {"pageRef", "authors", "tail"} and isinstance(authors, list)
                    and 0 < len(authors) <= len(batch) and isinstance(tail, list))
            keep = set(authors)
            require(len(keep) == len(authors) and keep <= {doc["by"] for doc in batch})
            prefix = [doc for doc in batch if doc["by"] in keep]
            require(len(prefix) + len(tail) <= events.PAGE_COUNT and tail == sorted(tail, key=events.order))
            batch = sorted(prefix + tail, key=events.order)
        else:
            require(set(data) == {"pageRef"})
        self.stats["expanded"] += 1
        return dict(ballot, value=dict(cmd, data=dict(pages=batch)))

    @staticmethod
    def reference(ballot, digest, known=None):
        """Use only the exact prefix a peer reported in this exchange."""
        cmd = ballot["value"]
        if not isinstance(digest, str) or len(digest) != 64 or cmd["kind"] != "pin":
            return ballot
        pages = cmd["data"]["pages"]
        if sm.digest(pages) == digest:
            data = dict(pageRef=digest)
        elif isinstance(known, dict) and 0 < len(known) <= events.PAGE_COUNT:
            found = {}
            for doc in pages:
                head = known.get(doc["by"])
                if (isinstance(head, list) and len(head) == 2 and type(head[0]) is int
                        and head[0] == doc["seq"] and head[1] == sm.digest(doc)):
                    found[doc["by"]] = doc["seq"]
            if not found or pages != sorted(pages, key=events.order):
                return ballot
            tail = [d for d in pages if d["seq"] > found.get(d["by"], 0)]
            data = dict(pageRef=digest, authors=sorted(found), tail=tail)
        else:
            return ballot
        return dict(ballot, value=dict(cmd, data=data))

    def idle(self):
        c = self.c
        return (self is c.checkpoints and not self.foreground and time.monotonic() >= self.next
                and c.clean() and not c.room.paused and c.me in c.state.voters
                and not c.tasks.corrupt and not c.reprints.dispatching and not c.content.verifying.locked()
                and not any(p.get("active") for p in c.state.plans.values()))

    def schedule(self, matched, surveys, hints):
        c = self.c
        now = time.monotonic()
        batch, size, digest = self.preview()
        first = (batch[0]["by"], batch[0]["seq"]) if batch else None
        if self.first != first:
            self.first, self.since = first, now
        voters = set(c.state.voters)
        references = {k for k in matched if digest and hints.get(k, {}).get("prefix") == digest}
        # A fast small reply is not a throughput test. A large optional
        # ballot must not require a full-page upload over a weak route.
        fast = {k for k in matched & voters if surveys[k][1] <= FAST
                and (k in references or size <= 16 * 1024 or
                     (surveys[k][1] <= .15 and not c.room.overlay_read(c.peer(k))))}
        qualified = (c.me in voters and batch and majority(voters, fast | {c.me})
                     and not c.journal.pending() and c.placement.local()["storage"])
        self.eligible_until = now + BACKOFF if qualified else 0
        if not qualified:
            self.sponsor = None
            return

        # Prefer a voter with a nearby majority, then stable admission order.
        # Two candidates can disagree during a partition. The normal journal
        # still requires fresh proofs from the original electorate.
        candidates = {k for k in matched & voters if hints.get(k, {}).get("candidate") is True} | {c.me}

        def nearby(k):
            hint = c.placement.local() if k == c.me else surveys[k][0]
            near = hint.get("near") if isinstance(hint, dict) else None
            if not isinstance(near, list):
                return False
            return majority(voters, {n for n in near if isinstance(n, str)} | {k})

        sponsor = max((k for k in c.state.joined if k in candidates), key=nearby)
        if self.sponsor != sponsor:
            self.sponsor, self.stable = sponsor, now
        if sponsor != c.me or now - self.stable < SETTLE or not self.idle():
            return
        if (len(batch) < events.PAGE_COUNT and len(batch) == len(self.source)
                and size < PAGE_BYTES and now - self.since < TAIL_AGE):
            return
        running = c.running.get("Checkpoint")
        if (running and not running.done()) or c.journal.lock.locked():
            return
        # Give a connected, lagging member a head start on repair. A damaged
        # or permanently slow minority cannot veto a healthy majority.
        if any(slot < c.state.slot for slot in c.progress.values()):
            if not self.lagging or self.lagging[0] != c.state.slot:
                self.lagging = c.state.slot, now
            if now - self.lagging[1] < BACKOFF:
                return
        else:
            self.lagging = None
        c.running["Checkpoint"] = asyncio.create_task(c.service_tick(
            "Checkpoint", c.channel, self.pin, c.journal.state, batch, digest, fast, references))

    async def pin(self, state, batch, digest, fast, references):
        c, journal = self.c, self.c.journal

        def idle():
            return self.idle() and journal.state is state and self.preview()[2] == digest

        async def call(who, method, body, timeout=2):
            # Skip unavailable paths for this one optional round. The signed
            # quorum is computed against *all* voters by Journal.collect.
            if who not in fast or self is not c.checkpoints or c.room.paused:
                return
            if method == "prepare" and not idle():
                return
            if method == "accept" and who in references:
                # This callback is bound to one optional pin. Do not transform
                # a recovered value or a repair of an older slot.
                require(body["value"]["kind"] == "pin" and body["value"]["data"]["pages"] is batch)
                body = dict(body, value=dict(body["value"], data=dict(pageRef=digest)))
                self.stats["acceptsByRef"] += 1
            rpc = c.call(who, method, body, timeout=min(timeout, 2), traffic=mesh_http.MAINTENANCE)
            if method != "prepare":
                return await rpc
            task = asyncio.create_task(rpc)
            self.preparing.add(task)
            try:
                return await task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                return None
            finally:
                self.preparing.discard(task)

        async def broadcast(message):
            if self is not c.checkpoints or not c.clean() or c.room.paused:
                return
            self.stats["committed"] += 1
            self.stats["events"] += len(batch)
            decision = message["decision"]
            cmd = dict(decision["value"], data=dict(pageRef=digest))
            short = dict(message, decision=dict(decision, value=cmd))

            async def send(who):
                # Only an opt-in, exact match may omit bytes. A miss on either
                # end is repaired by the ordinary full certificate/page path.
                compact = who in references
                self.stats["references"] += int(compact)
                await c.call(who, "commit", short if compact else message,
                             timeout=3, traffic=mesh_http.MAINTENANCE)

            await asyncio.gather(*(send(k) for k in c.state.active(c.log) - {c.me}))

        if not idle() or journal.lock.locked() or journal.pending():
            return
        self.stats["rounds"] += 1
        success = False
        try:
            success = await journal.propose(call, broadcast, "pin", dict(pages=batch), idle=idle)
        finally:
            self.next = max(self.next, time.monotonic() + (INTERVAL if success else BACKOFF))

    def diagnostics(self):
        c = self.c
        heads = c.journal.events.frontier()
        return dict(self.stats, pending=len(c.journal.events.sorted),
                    pinned=sum(h[0] for h in c.journal.state.pinned.values()),
                    heads={hashlib.sha256(k.encode()).hexdigest()[:10]: v for k, v in heads.items()},
                    sponsor=self.sponsor == c.me, accepting=c.journal.pending(),
                    waiting=max(0, round(self.next - time.monotonic())))
