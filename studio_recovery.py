"""Fast, advisory quorum visibility. Never substitute an observation for a ballot."""
import asyncio
import random
import time
from dataclasses import dataclass

from studio_plans import majority


@dataclass(frozen=True)
class Observation:
    started: float
    channel: object
    generation: int
    epoch: int
    voters: frozenset
    witnesses: dict
    cadences: dict


class Survey:
    """Only matching replies from this one survey can refresh its display hint."""

    def __init__(self, center):
        self.center = center
        self.channel = center.channel
        self.index = center.journal.state
        self.position = center.journal.position()
        self.network = center.room.network_generation
        self.voters = set(self.index.voters)
        self.matches = {}
        self.started = time.monotonic()
        self.recorded = 0
        self.ahead = False

    def observe(self, who, position, link):
        center = self.center
        if (center.channel is not self.channel or center.journal.state is not self.index
                or center.room.network_generation != self.network or center.room.paused):
            return
        if position[0] > self.position[0]:
            self.ahead = True
            # A later head can invalidate this round, never a newer barrier.
            if self.recorded and center.last_majority == self.recorded:
                center.last_majority = 0
            return
        if (self.ahead or who not in self.voters or position != self.position
                or time.monotonic() - self.started >= 15 or not center.clean() or center.journal.pending()):
            return
        self.matches[who] = link
        live = {key for key, original in self.matches.items() if (pk := center.peer(key))
                and center.room.links.get(pk) is original and center.room.replica_target(pk)}
        # A late sibling cannot grant another 15 seconds to an early reply,
        # nor can this round replace or later revoke a newer verification.
        if ((self.started > center.last_majority or self.recorded == center.last_majority == self.started)
                and majority(self.voters, live | {center.me})
                and center.recovery.confirm(self.started, live)):
            self.recorded = self.started


class Recovery:
    """One independent read at a time, even when a repair blocks the next survey.

    Wake on path acquisition. Allow fast offers to finish first. When normal
    surveys suffice this worker sends nothing. A prewarm is only a wakeup.
    """

    def __init__(self, center, errors):
        self.center, self.errors = center, errors
        self.changed = asyncio.Event()
        self.arrived = asyncio.Event()
        self.checking = None
        self.reset()

    def reset(self):
        self.proof = None
        self.started = time.monotonic()
        self.failed_at = {}
        self.lost_hop = None
        self.lost_at = 0

    def first_hop(self, pk):
        room = self.center.room
        target = room.replica_target(pk)
        return target if not target or target == pk else room.studio.gateway(target)

    def confirm(self, started, responders):
        """Publish a display hint from exactly one round, with its original age.

        Keep the actual witnesses (including their pairing identity). A new
        socket to another voter cannot stand in for one of these replies.
        """
        c = self.center
        if started < c.last_majority or time.monotonic() - started >= 15:
            return False
        voters = frozenset(c.state.voters)
        links = {}
        for who in voters.intersection(responders) - {c.me}:
            pk = c.peer(who)
            if pk and self.failed_at.get(who, 0) < started and (hop := self.first_hop(pk)):
                links[who] = (c.room.links[pk], hop)
        if not majority(voters, set(links) | {c.me}):
            return False
        clocks = {hop: c.room.overlay_cadences[hop] for _, hop in links.values()
                  if hop in c.room.overlay_cadences}
        self.proof = Observation(started, c.channel, c.room.network_generation, c.state.epoch, voters, links, clocks)
        c.last_majority = started
        # Stop extra reconnect work even if a different voter restored quorum.
        self.lost_hop = None
        return True

    def confirmed(self, age=15):
        c = self.center
        if not self.proof or not c.last_majority:
            return False
        proof = self.proof
        now = time.monotonic()
        if (proof.started != c.last_majority or proof.channel is not c.channel
                or proof.generation != c.room.network_generation or proof.epoch != c.state.epoch
                or proof.voters != set(c.state.voters) or now - proof.started >= age):
            return False

        def timely(hop):
            clock = proof.cadences.get(hop)
            return clock is None or (clock is c.room.overlay_cadences.get(hop)
                                     and clock.covers(proof.started, now))

        live = {who for who, (link, hop) in proof.witnesses.items()
                if self.failed_at.get(who, 0) < proof.started and (pk := c.peer(who))
                and c.room.links.get(pk) is link and self.first_hop(pk) == hop and timely(hop)}
        return majority(proof.voters, live | {c.me})

    def failed(self, who, started):
        """Only newer negative evidence fences a witness. Never grant a vote."""
        c = self.center
        if (not c.channel or c.problem or c.room.workspace.log is not c.log
                or who not in c.journal.state.voters or started < c.last_majority):
            return
        # Fence replies already in flight at the instant the failure was
        # seen, including other responses from that same unfinished survey.
        was_confirmed = self.confirmed()
        self.failed_at[who] = time.monotonic()
        if was_confirmed and not self.confirmed():
            # The control socket can fail before a long-lived overview, or
            # between polls on a legacy peer. Wake just this first hop once.
            if self.proof and who in self.proof.witnesses:
                _, hop = self.proof.witnesses[who]
                self.lost_hop = hop
                self.lost_at = time.monotonic()
                if entry := c.room.background.get(hop):
                    entry[3].lost.set()
            self.changed.set()

    def timeout(self, started):
        if self.proof and started >= self.proof.started:
            for who in self.proof.witnesses:
                self.failed(who, started)

    def interrupted(self, pk):
        """A broken first hop also invalidates indirect witnesses using it."""
        c = self.center
        if not c.channel or c.problem or c.room.workspace.log is not c.log:
            return
        now = time.monotonic()
        # The directory may already have withdrawn this very path.
        witnesses = self.proof.witnesses if self.proof else {}
        affected = False
        for who in set(c.journal.state.voters) - {c.me}:
            peer = c.peer(who)
            if ((who in witnesses and witnesses[who][1] == pk)
                    or peer and (peer == pk or self.first_hop(peer) == pk)):
                self.failed(who, now)
                affected = True
        if affected:
            self.changed.set()

    def returning(self, pk=None, *, window=15):
        return (self.lost_hop is not None and (pk is None or self.lost_hop == pk)
                and time.monotonic() - self.lost_at < window)

    def urgent(self, pk):
        """Scheduling only. Don't touch the vault from the network loop."""
        return (pk in self.voter_hosts() or
                bool(self.proof and any(hop == pk for _, hop in self.proof.witnesses.values())))

    def starting(self, pk):
        # An offline restart has no old sample or lost_hop. Bound the
        # accelerated search to the current electorate and first survey.
        return (self.proof is None and time.monotonic() - self.started < 180
                and pk in self.voter_hosts())

    def search_budget(self, pk):
        """Upper bound on retry spacing while isolated, never a route or vote.

        A quiet network may return without *any* address or CLI change. Keep
        a low-rate dial on the voter paths we need, even after the initial
        burst. Scale down per peer for bigger councils. This check runs in
        the transport loop and only reads in-memory scheduling hints.
        """
        c = self.center
        if not c.channel or c.problem or c.room.workspace.log is not c.log or c.room.paused:
            return None
        state = c.journal.state
        if majority(state.voters, {c.me}):
            return None
        proof = self.proof
        if proof and proof.channel is c.channel and proof.epoch == state.epoch:
            if (self.lost_hop is None and proof.generation == c.room.network_generation
                    and proof.started == c.last_majority and time.monotonic() - proof.started < 15):
                return None
            # A partition is not a reason to poll a voter that was already
            # asleep. Keep the last working first hops on the shorter timer.
            if pk != self.lost_hop and not any(hop == pk for _, hop in proof.witnesses.values()):
                return None
        hosts = self.voter_hosts()
        if pk not in hosts and pk != self.lost_hop:
            return None
        return min(16., max(4., len(hosts) * 1.5))

    def notify(self):
        self.changed.set()
        # Wake every waiter for this transition. A later arrival must be a
        # new signal, even if the worker has not yet consumed "changed".
        self.arrived.set()
        self.arrived = asyncio.Event()

    async def wait_for_voter(self, who, channel, index, network):
        """Do not wait for a stalled sibling to discover a second route."""
        c = self.center
        try:
            async with asyncio.timeout(3):
                while (channel is c.channel and c.room.network_generation == network
                       and index is c.journal.state and self.needed()):
                    if (pk := c.peer(who)) and c.room.replica_target(pk):
                        return pk
                    await self.arrived.wait()
        except TimeoutError:
            return

    def voter_hosts(self):
        # Scheduling preference only. Don't read the vault from the network
        # loop, even if local storage is busy or awaiting recovery.
        c = self.center
        if not c.channel or c.problem or c.room.workspace.log is not c.log:
            return set()
        return {c.log.active[k]["id"] for k in c.journal.state.voters if k in c.log.active and k != c.me}

    def reachable(self):
        c = self.center
        if not c.channel or c.problem or c.room.workspace.log is not c.log:
            return False
        voters = set(c.journal.state.voters)
        live = {key for key in voters - {c.me} if (pk := c.peer(key)) and c.room.replica_target(pk)}
        return majority(voters, live | {c.me})

    def needed(self):
        center = self.center
        if (not center.clean() or center.room.paused or center.journal.pending()
                or self.confirmed(age=9)):
            return False
        voters = set(center.state.voters)
        if majority(voters, {center.me}):
            return False
        return self.reachable()

    async def verify(self):
        """At most one background round. A waiter never cancels its owner."""
        if self.checking:
            await self.checking.wait()
            return
        self.checking = asyncio.Event()
        try:
            # An arriving voter may race a stalled sibling. Each gets at
            # most one original three-second request budget in this round.
            async with asyncio.timeout(6):
                await self.center._verify_majority(recovery=True)
            self.center.wake.set()
        finally:
            self.checking.set()
            self.checking = None

    async def check_electorate(self):
        """A new electorate cannot inherit the old hint. Give only a short
        local head start to an eligible service handover. Slow paths continue
        on the normal recovery worker, independently of service heartbeats.
        """
        try:
            if self.needed():
                async with asyncio.timeout(.3):
                    await self.verify()
        except self.errors:
            self.changed.set()

    async def run(self):
        failures = 0
        while True:
            self.changed.clear()
            try:
                if self.needed():
                    # Briefly coalesce simultaneous route notifications and
                    # let a fast local offer finish before probing.
                    await asyncio.sleep(0 if self.returning() else .035)
                    if self.needed():
                        await self.verify()
                failures = 0
            except self.errors:
                # Short, jittered retries only while the address book still
                # contains enough paths. Don't spin on sleeping voters.
                failures = min(failures + 1, 4)
            delay = min(2., .3 * 2**(failures - 1)) if failures else 2.
            try:
                await asyncio.wait_for(self.changed.wait(), random.uniform(.7 * delay, delay) if failures else delay)
            except TimeoutError:
                pass
