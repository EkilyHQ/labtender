"""Coalesced live view notifications and a bounded failure detector for status GETs.

A notification has no contents or authority. Consumers re-read current authorized
views, never a backlog. A gap can withhold a hint, never authorize a write.
"""
import asyncio
from collections import deque, OrderedDict
import math
import random
from statistics import NormalDist
import time

# All current senders collect once every 2s. Allow for scheduling and slow links.
PERIOD = 2
FRESH = 10
COALESCE = .12
PHI_LIMIT = 4
TAIL = NormalDist().inv_cdf(1 - 10**-PHI_LIMIT)


class Feed:
    def __init__(self):
        self.changed = asyncio.Event()
        self.dashboard = asyncio.Event()
        self.latest = None
        self.timing = Timing()

    def notify(self, *, dashboard_only=False):
        previous, self.dashboard = self.dashboard, asyncio.Event()
        previous.set()
        if not dashboard_only:
            previous, self.changed = self.changed, asyncio.Event()
            previous.set()

    def collected(self, sample):
        self.latest = sample
        self.timing.mark("collect", stamp=sample["timestamp"], age=sample.age(),
                         clock=dict(session=sample.session, number=sample.number))
        self.notify()


class Timing:
    """Bounded, process-local timings. Store no device data, IPs, keys or payloads."""
    def __init__(self):
        self.events = deque(maxlen=512)
        self.last = OrderedDict()

    def mark(self, phase, peer=None, *, source=None, stamp=None, clock=None, age=None, hops=0, error=None):
        key = phase, peer, source
        now = time.monotonic()
        marker = (stamp, (clock or {}).get("session"), (clock or {}).get("number"), hops)
        previous = self.last.get(key)
        if previous and previous[0] == marker and not error:
            return
        event = dict(phase=phase, time=round(time.time(), 3), tick=round(now, 3))
        if peer:
            event["peer"] = peer
        if source:
            event.update(source=source, hops=hops)
        if stamp is not None:
            event.update(stamp=stamp, age=round(age, 3))
        if clock:
            event.update(session=clock["session"], number=clock["number"])
        if previous:
            event["interval"] = round(now-previous[1], 3)
        if error:
            event["reason"] = error
        if phase == "receive" and (loss := self.last.pop(("loss", peer, None), None)):
            event["restoredAfter"] = round(now-loss[1], 3)
        if phase == "loss" and previous:
            return
        self.events.append(event)
        self.last[key] = marker, now
        self.last.move_to_end(key)
        if len(self.last) > 512:
            self.last.popitem(last=False)

    def advertised(self, peer, directory):
        for host in directory.get("hosts", ()):
            sample = host.get("sample")
            if sample and host["devices"]:
                self.mark("send", peer, source=host["path"][-1], stamp=sample["at"],
                          age=sample["age"], clock=sample.get("clock"), hops=len(host["path"]))

    def report(self, allowed):
        return [e.copy() for e in self.events if all(
            e[k] in allowed for k in ("peer", "source") if k in e)]


async def wait_for_change(signal, *, timeout, views=None):
    """Also wake an SSE subscriber for completed catalog reads. Leave no waiters."""
    if views is None:
        try:
            async with asyncio.timeout(timeout):
                await signal.wait()
        except TimeoutError:
            pass
        return
    pending = [asyncio.create_task(event.wait()) for event in (signal, views)]
    try:
        await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def revision(directory):
    # Age changes on every export. Only new observations or route changes
    # justify a second push inside the current collector period.
    return tuple((tuple(h["path"]), h["seal"], h["online"], h.get("sample", {}).get("at"))
                 for h in directory.get("hosts", ()) if h.get("devices"))


class Cadence:
    """Phi accrual detector for the interarrival time of *advancing* samples.

    Normal tail probability 1e-4 corresponds to phi 4. Use its inverse directly
    for an asyncio deadline instead of polling a suspicion score. Bounds keep
    a single delayed sample from postponing reconnection beyond freshness.
    """
    def __init__(self):
        self.intervals = deque([PERIOD], maxlen=64)
        self.previous = self.latest = None
        self.valid_after = -math.inf
        self.window = 0

    def covers(self, started, now):
        """Withhold an old hint only if both the feed and its witness fell silent.

        A separately signed reply may come in while the feed is slow. A
        single-response peer has no stream cadence to apply to its replies.
        The caller always enforces the original majority age limit as well.
        """
        return (self.latest is None or
                started > self.valid_after and now - max(self.latest, started) < self.window)

    def observe(self, seen):
        if self.latest is not None and seen - self.latest >= self.window:
            # No clock sampling is necessary during a gap. A late frame
            # must never revive a round that expired inside that gap.
            self.valid_after = max(self.valid_after, seen - self.window)
        self.latest = seen
        if self.previous is not None:
            gap = seen - self.previous
            if 0 < gap < FRESH:
                self.intervals.append(gap)
        self.previous = seen
        mean = sum(self.intervals) / len(self.intervals)
        deviation = math.sqrt(sum((x - mean)**2 for x in self.intervals) / len(self.intervals))
        self.window = min(6.5, max(3.5, mean + TAIL * max(.45, deviation)))
        return self.window


def retry_delay(failures, last, *, now=None, urgent=False, elapsed=0, lost_quorum=False, starting=False,
                search_budget=None):
    # Recent peers should recover quickly, but don't poll a sleeping machine
    # at this rate forever. Equal jitter avoids reconnecting the whole studio
    # at once after an access point restarts.
    now = time.monotonic() if now is None else now
    if urgent and last is not None and now - last < (60 if lost_quorum else 15):
        # A recently active voting path gets a brief, bounded fast retry.
        # Include time already spent dialing in the backoff. A slow,
        # unsuccessful handshake itself spaces retries by at least 1s.
        # Only the hop whose loss actually cost the last majority receives
        # the longer fast window. Never accelerate every missing member.
        cap = .85 if lost_quorum else 1.
        limit = max(.2, min(cap, .16 * 2**min(failures, 3)) - elapsed)
        return random.uniform(limit/2, limit)
    recent = last is not None and now - last < 180
    # The route's TLS lease ends at 60 s. It is independent of the
    # last authenticated *sample*. Keep just the decisive hop responsive
    # after a longer outage. An isolated node still needs occasional
    # attempts even when it has been offline since before startup.
    returning = urgent and lost_quorum and last is not None and now - last < 600
    cap = 1.5 if recent else 3. if returning else search_budget or 16
    if starting or (returning and failures >= 4 and 90 <= now - last < 180):
        cap = 2.5
    limit = min(cap, .5 * 2**min(failures, 5))
    if (returning or starting or search_budget is not None and not recent) and elapsed:
        limit = max(.5, limit - elapsed)
    return random.uniform(limit/2, limit)
