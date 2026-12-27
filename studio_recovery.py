"""Fast, advisory quorum visibility. Never substitute an observation for a ballot."""
import asyncio
import time

from studio_plans import majority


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
        if (self.recorded or self.ahead or who not in self.voters or position != self.position
                or time.monotonic() - self.started >= 15 or not center.clean() or center.journal.pending()):
            return
        self.matches[who] = link
        live = {key for key, original in self.matches.items() if (pk := center.peer(key))
                and center.room.links.get(pk) is original and center.room.replica_target(pk)}
        # A late sibling cannot grant another 15 seconds to an early reply,
        # nor can this round replace or later revoke a newer verification.
        if self.started > center.last_majority and majority(self.voters, live | {center.me}):
            self.recorded = center.last_majority = self.started


class Recovery:
    """One independent read at a time, even when a repair blocks the next survey.

    Wake on path acquisition. Allow fast offers to finish first. When normal
    surveys suffice this worker sends nothing. A prewarm is only a wakeup.
    """

    def __init__(self, center, errors):
        self.center, self.errors = center, errors
        self.changed = asyncio.Event()
        self.arrived = asyncio.Event()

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
                or center.last_majority and time.monotonic() - center.last_majority < 9):
            return False
        voters = set(center.state.voters)
        if majority(voters, {center.me}):
            return False
        return self.reachable()

    async def run(self):
        center = self.center
        while True:
            self.changed.clear()
            try:
                if self.needed():
                    await asyncio.sleep(.3)
                    if self.needed():
                        # Neither acquire an interactive slot nor run any of
                        # the prepare/accept/commit or recovery write paths.
                        # A missing voter may join during the first probe. It
                        # still gets at most one three-second fresh request.
                        async with asyncio.timeout(6):
                            await center._verify_majority(recovery=True)
                        center.wake.set()
            except self.errors:
                pass
            try:
                await asyncio.wait_for(self.changed.wait(), 2)
            except TimeoutError:
                pass
