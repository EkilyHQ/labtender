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
RECOVERY = "recovery"
CONTROL_LIMITS = {WARM: 1, SURVEY: 2, INTERACTIVE: 2, MAINTENANCE: 1, RECOVERY: 2}


async def guard_handshake(request):
    """Release an unowned TCP stream if cancellation interrupts start_tls.

    httpcore 1.0.9 assigns the connection to its pool only after TLS. The
    AnyIO backend closes handshake errors but CancelledError is a BaseException.
    Retain only this request's in-flight stream until that handoff.
    """
    if request.url.scheme != "https":
        return
    previous = request.extensions.get("trace")
    pending = None

    async def trace(name, info):
        nonlocal pending
        if name == "connection.connect_tcp.complete":
            pending = info.get("return_value")
        elif name in ("connection.start_tls.complete", "connection.start_tls.failed"):
            stream, pending = pending, None
            if stream is not None and isinstance(info.get("exception"), asyncio.CancelledError):
                try:
                    await stream.aclose()
                except OSError:
                    pass
        if previous:
            try:
                await previous(name, info)
            except BaseException:
                # An aborted preconnect has no TLS stream for httpcore to
                # retire. Close only the unclaimed, request-local TCP socket.
                if pending is not None:
                    await pending.aclose()
                    pending = None
                raise

    request.extensions["trace"] = trace


class Timings:
    """One route, one traffic class. Never keep trace arguments or URLs."""
    phases = {"connection.connect_tcp": "tcp", "connection.start_tls": "tls",
              "http11.receive_response_headers": "headers", "http2.receive_response_headers": "headers"}

    def __init__(self):
        self.samples = {stage: deque(maxlen=128) for stage in ("wait", *self.phases.values())}
        self.failures = dict.fromkeys(self.phases.values(), 0)
        self.http2 = 0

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
                if name == "http2.receive_response_headers.complete":
                    self.http2 += 1
                if event == "failed":
                    self.failures[phase] += 1

        request.extensions["trace"] = trace

    def report(self):
        return {k: dict(samples=len(v), p95Ms=round(1000 * sorted(v)[math.ceil(.95 * len(v)) - 1], 1),
                        failed=self.failures.get(k, 0)) for k, v in self.samples.items() if v}


def control_pool(route):
    # httpcore sets ALPN on its SSL context. Keep negotiating control dials
    # away from the HTTP/1.1 contexts for status, uploads and old peers.
    return Background(route.control or route.context, lanes=CONTROL_LIMITS,
                      fallback=route.context if route.control else None)


class Background(httpx.AsyncBaseTransport):
    """Clients borrow sockets, never another caller's cookies or authorization."""

    def __init__(self, context, *, capacity=2, lanes=None, fallback=None, keepalive=3):
        limits = lanes or {None: capacity}
        capacity = sum(limits.values())
        self.secondary = Background(fallback, capacity=capacity - 1, keepalive=14) if fallback else None
        self.primary = 0
        self.free = asyncio.Event()
        self.free.set()
        self.bootstrap = False
        self.pool = httpx.AsyncHTTPTransport(
            verify=context, retries=0, trust_env=False, http2=fallback is not None,
            # A survey starts every 5s, with up to 8s for a slow sibling.
            # Do not discard a working control connection between rounds.
            limits=httpx.Limits(max_connections=2 if fallback else capacity,
                                max_keepalive_connections=1 if fallback else capacity,
                                keepalive_expiry=14 if lanes else keepalive),
        )
        self.slots = {key: asyncio.BoundedSemaphore(limit) for key, limit in limits.items()}
        self.counts = {key: dict(limit=limit, requests=0, queued=0, cancelled=0, maxWaitMs=0, independent=0)
                       for key, limit in limits.items()}
        self.timings = {key: Timings() for key in limits if key}
        self.active = 0
        self.last_response = None
        self.fallback = fallback
        self.opening = set()
        self.retired = False

    @property
    def http2(self):
        return sum(t.http2 for t in self.timings.values())

    def idle(self):
        # HTTPX 0.29 wraps httpcore's read-only connection inventory. Keep
        # access optional and local. Only the transport may assign a socket.
        try:
            core = getattr(self.pool, "_pool", None)
            return any(conn.is_idle() and conn.is_available() and not conn.has_expired()
                       for conn in getattr(core, "connections", ()))
        except (AttributeError, OSError, ValueError):
            return False

    def independent(self, lane):
        if not self.secondary:
            return False
        if not self.primary:
            # A short request after an outage can find the only idle TLS
            # connection in the HTTP/1.1 pool. Leave warmup on the main pool.
            return lane != WARM and not self.idle() and self.secondary.idle()
        if self.primary >= 2:
            return True
        if self.bootstrap and lane in (SURVEY, RECOVERY):
            return False
        return lane != INTERACTIVE or bool(self.opening) or not self.http2

    async def handle_async_request(self, request):
        await guard_handshake(request)
        token = object()
        if self.fallback is not None:
            previous = request.extensions["trace"]

            async def mark(name, info):
                if name == "connection.connect_tcp.started":
                    self.opening.add(token)
                await previous(name, info)

            request.extensions["trace"] = mark
        try:
            response = await self.pool.handle_async_request(request)
        finally:
            self.opening.discard(token)
        if response.status_code == 200:
            self.last_response = time.monotonic()
        return response

    @asynccontextmanager
    async def keep_warm(self, probe):
        """Also work with paired hosts that still have a four-second keepalive."""
        async def maintain():
            while True:
                age = time.monotonic() - self.last_response if self.last_response is not None else float("inf")
                if age < 2:
                    await asyncio.sleep(2 - age)
                elif self.secondary and (self.slots[WARM].locked() or self.primary and age < 5):
                    # A pending control read is already keeping this path active.
                    await asyncio.sleep(.25)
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
    async def borrow(self, timeout, valid, lane=None, *, bootstrap=False):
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
            # httpcore 1.0.9 serializes reads inside an H2 connection. With
            # multiple stalled readers another stream can have a complete
            # reply buffered, yet still wait for an unrelated read lock.
            # Reserve the second stream for foreground traffic, and never
            # wait behind an unfinished TLS/SETTINGS negotiation.
            # On startup the public warmup can still be receiving its final
            # bytes when the first status arrives. Share that connection for
            # one initial signed read instead of paying another full dial.
            if (lane == RECOVERY and self.secondary and self.primary and not self.secondary.idle()
                    and (self.primary == 2 or not self.bootstrap and not self.opening)):
                # A survey may still be reading on the only warm connection.
                # Yield briefly within this background read's existing budget.
                try:
                    async with asyncio.timeout(.55):
                        await self.free.wait()
                except TimeoutError:
                    pass
                if self.retired or not valid():
                    raise httpx.RequestError("Peer route changed")
            side = self.independent(lane)
            if side:
                metrics["independent"] += 1
            else:
                self.primary += 1
                self.free.clear()
            if bootstrap and not side:
                self.bootstrap = True
            self.active += 1
            try:
                hooks = {"request": [self.timings[lane].attach]} if lane else {}
                transport = self.secondary if side else self
                async with httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False, event_hooks=hooks,
                                             follow_redirects=False, headers={"Accept-Encoding": "identity"}) as client:
                    yield client
            finally:
                if bootstrap and not side:
                    self.bootstrap = False
                if not side:
                    self.primary -= 1
                    if not self.primary:
                        self.free.set()
                self.active -= 1
                if self.retired and not self.active:
                    await self.close_pools()
        finally:
            slots.release()

    def report(self):
        return {k: dict(self.counts[k], http2=t.http2, phases=t.report()) for k, t in self.timings.items()}

    async def close_pools(self):
        try:
            await self.pool.aclose()
        finally:
            if self.secondary:
                await self.secondary.retire()

    async def retire(self):
        self.retired = True
        if not self.active:
            await self.close_pools()


class Renewal:
    """Open one signed replacement before giving up a working status stream.

    Only headers may be staged. The normal verifier must accept the matching
    signature and every frame before anything reaches a snapshot.
    """

    def __init__(self):
        self.pending = None
        self.warmup = None

    def verified(self):
        if self.warmup:
            self.warmup.ready.set()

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
        if self.warmup:
            await self.warmup.close()
            self.warmup = None
        if self.pending is not None:
            task, self.pending = self.pending, None
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, tuple):
                await result[0].aclose()
