"""Bounded HTTPX transport reuse for a single paired overlay route."""
import asyncio
from collections import deque
import math
import time
from contextlib import asynccontextmanager

import httpx

# Includes TCP, pinned TLS and the first HTTP response. Data age is separate.
OVERLAY_DIAL = 24
# A synthetic read can wait through TCP setup, TLS and an additional RTT.
# Ordinary control calls still have their own, shorter outer deadlines.
PROBE_DEADLINE = 40
# A signed catch-up page can include 128 events and require a separate dial.
PAGE_DEADLINE = 40

# A relay can be the first hop for two other voters. Reserve both attempts
# even while a slow prewarm, two surveys and a repair are all in flight.
WARM, SURVEY, INTERACTIVE, MAINTENANCE = "warm", "survey", "interactive", "maintenance"
CONTROL_LIMITS = {WARM: 1, SURVEY: 2, INTERACTIVE: 2, MAINTENANCE: 1}


class Timings:
    """One route, one traffic class. Never keep trace arguments or URLs."""
    phases = {"connection.connect_tcp": "tcp", "connection.start_tls": "tls",
              "http11.receive_response_headers": "headers"}

    def __init__(self):
        self.samples = {stage: deque(maxlen=128) for stage in ("wait", *self.phases.values())}
        self.failures = dict.fromkeys(self.phases.values(), 0)

    async def attach(self, request):
        starts = {}

        async def trace(name, _):
            key, _, event = name.rpartition(".")
            phase = self.phases.get(key)
            if not phase:
                return
            if event == "started":
                starts[phase] = time.monotonic()
            elif phase in starts:
                self.samples[phase].append(time.monotonic() - starts.pop(phase))
                if event == "failed":
                    self.failures[phase] += 1

        request.extensions["trace"] = trace

    def report(self):
        return {k: dict(samples=len(v), p95Ms=round(1000 * sorted(v)[math.ceil(.95 * len(v)) - 1], 1),
                        failed=self.failures.get(k, 0)) for k, v in self.samples.items() if v}


class Background(httpx.AsyncBaseTransport):
    """Clients borrow sockets, never another caller's cookies or authorization."""

    def __init__(self, context, *, capacity=2, lanes=None):
        limits = lanes or {None: capacity}
        capacity = sum(limits.values())
        self.pool = httpx.AsyncHTTPTransport(
            verify=context, retries=0, trust_env=False,
            limits=httpx.Limits(max_connections=capacity, max_keepalive_connections=capacity, keepalive_expiry=3),
        )
        self.slots = {key: asyncio.BoundedSemaphore(limit) for key, limit in limits.items()}
        self.counts = {key: dict(limit=limit, requests=0, queued=0, cancelled=0, maxWaitMs=0)
                       for key, limit in limits.items()}
        self.timings = {key: Timings() for key in limits if key}
        self.active = 0
        self.last_response = None
        self.retired = False

    async def handle_async_request(self, request):
        response = await self.pool.handle_async_request(request)
        if response.status_code == 200:
            self.last_response = time.monotonic()
        return response

    @asynccontextmanager
    async def keep_warm(self, probe):
        """Do not let the four-second server keepalive lapse between surveys."""
        async def maintain():
            while True:
                age = time.monotonic() - self.last_response if self.last_response is not None else float("inf")
                if age < 2:
                    await asyncio.sleep(2 - age)
                else:
                    # One bounded, read-only probe. No speculative operations.
                    delay = await probe(age >= 3)
                    await asyncio.sleep(delay)

        worker = asyncio.create_task(maintain())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    @asynccontextmanager
    async def borrow(self, timeout, valid, lane=None):
        # Reserve capacity per class, but share *idle* authenticated TLS
        # sockets. A separate cold pool would lose the benefit of prewarming.
        slots, metrics = self.slots[lane], self.counts[lane]
        metrics["requests"] += 1
        waiting = slots.locked()
        start = time.monotonic()
        if waiting:
            metrics["queued"] += 1
        try:
            await slots.acquire()
        except asyncio.CancelledError:
            metrics["cancelled"] += 1
            raise
        finally:
            if lane:
                self.timings[lane].samples["wait"].append(time.monotonic() - start)
            if waiting:
                metrics["maxWaitMs"] = max(metrics["maxWaitMs"], round(1000 * (time.monotonic() - start)))
        try:
            # Route or membership may have changed while waiting for capacity.
            if self.retired or not valid():
                raise httpx.RequestError("Peer route changed")
            self.active += 1
            try:
                hooks = {"request": [self.timings[lane].attach]} if lane else {}
                async with httpx.AsyncClient(transport=self, timeout=timeout, trust_env=False, event_hooks=hooks,
                                             follow_redirects=False, headers={"Accept-Encoding": "identity"}) as client:
                    yield client
            finally:
                self.active -= 1
                if self.retired and not self.active:
                    await self.pool.aclose()
        finally:
            slots.release()

    def report(self):
        return {k: dict(self.counts[k], phases=t.report()) for k, t in self.timings.items()}

    async def retire(self):
        self.retired = True
        if not self.active:
            await self.pool.aclose()


class Renewal:
    """Open one signed replacement before giving up a working status stream.

    Only headers may be staged. The normal verifier must accept the matching
    signature and every frame before anything reaches a snapshot.
    """

    def __init__(self):
        self.pending = None

    async def _open(self, client, url, headers):
        async with asyncio.timeout(OVERLAY_DIAL):
            response = await client.send(client.build_request("GET", url, headers=headers), stream=True)
            return response, headers

    def start(self, client, url, headers):
        if self.pending is None:
            self.pending = asyncio.create_task(self._open(client, url, headers))

    @property
    def ready(self):
        return self.pending is not None and self.pending.done()

    def dial_failed(self, transport_loss):
        # A failed dial is not evidence against the established stream. A
        # received response (even 403) always goes to the normal verifier.
        if not self.ready or self.pending.cancelled():
            return False
        if transport_loss(self.pending.exception()):
            self.pending = None
            return True
        return False

    @asynccontextmanager
    async def stream(self, client, url, headers):
        if self.pending is None:
            async with client.stream("GET", url, headers=headers) as response:
                yield response, headers
        else:
            pending, self.pending = self.pending, None
            response, signed = await pending
            try:
                yield response, signed
            finally:
                await response.aclose()

    async def close(self):
        if self.pending is not None:
            task, self.pending = self.pending, None
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, tuple):
                await result[0].aclose()
