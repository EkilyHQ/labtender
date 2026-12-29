"""Bounded HTTPX transport reuse for a single paired overlay route."""
import asyncio
from collections import deque
import math
import ssl
from statistics import median
import time
from contextlib import asynccontextmanager

import anyio
import httpx

# Includes TCP, pinned TLS and the first HTTP response. Data age is separate.
OVERLAY_DIAL = 24
# Keep one long dial for slow relays, plus at most one spare before any
# GET. Gradually leave enough time for a slow *replacement* to finish too.
RECONNECT_INTERVALS = (2.5, 2.5, 3., 4., 4., 5.)
# A synthetic read can wait through TCP setup, TLS and an additional RTT.
# Ordinary control calls still have their own, shorter outer deadlines.
PROBE_DEADLINE = 40
# A signed catch-up page can include 128 events and require a separate dial.
PAGE_DEADLINE = 40

# A relay can be the first hop for two other voters. Reserve both attempts
# even while a slow prewarm, two surveys and a repair are all in flight.
WARM, SURVEY, INTERACTIVE, MAINTENANCE = "warm", "survey", "interactive", "maintenance"
RECOVERY = "recovery"
HEDGE = "hedge"
CONTROL_LIMITS = {WARM: 1, SURVEY: 2, INTERACTIVE: 2, MAINTENANCE: 1, RECOVERY: 2, HEDGE: 1}
# Adapt for a few survey rounds when a dial alone used at least a third
# of a short probe deadline. Never change the signed request's deadline.
SLOW_DIAL = 1
SLOW_WINDOW = 180
STANDBY_WINDOW = 45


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


def transport_loss(error):
    """Only an interrupted connection may trigger another read path."""
    if not isinstance(error, (httpx.NetworkError, httpx.TimeoutException,
                              httpx.RemoteProtocolError, OSError)):
        return False
    # Cancelling a pending TLS read can leave SSLWantReadError behind the
    # CancelledError in a timeout's context. That is a request for more I/O,
    # not a TLS failure. Never skip a verification error further down.
    timed_out = isinstance(error, (TimeoutError, httpx.TimeoutException))
    seen = set()
    while error is not None and id(error) not in seen:
        if (isinstance(error, ssl.SSLError)
                and not (timed_out and isinstance(error, (ssl.SSLWantReadError, ssl.SSLWantWriteError)))):
            return False
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return True


def certificate_changed(error):
    """HTTPX and httpcore may both wrap OpenSSL's verification error."""
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, ssl.SSLCertVerificationError):
            return True
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return False


async def reconnect_get(client, url, headers, valid):
    """Race only TCP + pinned TLS, never HTTP. Caller owns the single response.

    Both legs use the HTTPX status pool and the same immutable signed request.
    httpcore awaits its trace before sending headers. Claim the request there,
    without yielding. No retry of an HTTP refusal, body timeout or write. If
    the transport supplies no dial trace there is only the ordinary request.
    """
    claimed = asyncio.get_running_loop().create_future()
    connecting = False
    in_tls = set()

    async def gate(name, info):
        nonlocal connecting
        if name == "connection.connect_tcp.started":
            connecting = True
        if name == "connection.start_tls.started":
            in_tls.add(asyncio.current_task())
        if name in ("http11.send_request_headers.started", "http2.send_request_headers.started"):
            if claimed.done() or not valid():
                raise httpx.RequestError("Superseded overlay connection")
            claimed.set_result(asyncio.current_task())

    def start():
        request = client.build_request("GET", url, headers=headers, extensions={"trace": gate})
        return asyncio.create_task(client.send(request, stream=True))

    return await race_handshake(start, valid, claimed=claimed, connecting=lambda: connecting, in_tls=in_tls)


async def race_handshake(start, valid, *, claimed=None, connecting=None, in_tls=None):
    """Keep the original timeout and one replaceable pre-HTTP socket at most.

    A public certificate fetch carries no request. For a pinned GET, the
    first leg to claim headers always owns the response, even a refusal.
    """
    if claimed is None:
        claimed = asyncio.get_running_loop().create_future()
    active = [start()]
    extended = False
    try:
        for interval in (*RECONNECT_INTERVALS, None):
            started = time.monotonic()
            done, _ = await asyncio.wait([claimed, *active], timeout=interval,
                                         return_when=asyncio.FIRST_COMPLETED)
            if claimed.done():
                winner = claimed.result()
                break
            if done:
                # A pre-header socket may close just as the other starts.
                # Keep the survivor on the original schedule: otherwise two
                # stale TLS connections can consume the entire dial budget.
                finished = next(task for task in active if task in done)
                if (len(active) == 1 or finished.cancelled() or
                        not transport_loss(finished.exception()) or not valid()):
                    winner = finished
                    break
                if finished is active[1] and in_tls is not None and active[0] not in in_tls:
                    # A refused spare must not evict a slow primary TCP dial.
                    winner = active[0]
                    break
                active.remove(finished)
                extended = False
                if interval is None:
                    winner = active[0]
                    break
                remaining = max(0., started + interval - time.monotonic())
                done, _ = await asyncio.wait([claimed, active[0]], timeout=remaining,
                                             return_when=asyncio.FIRST_COMPLETED)
                if done:
                    winner = active[0]
                    break
            if connecting and not connecting():
                winner = active[0]
                break
            if not valid():
                raise OSError("Overlay changed")
            if len(active) == 2:
                spare = active[-1]
                # A former network may accept TCP but leave TLS hanging.
                # Don't repeatedly cancel a genuinely slower new TCP route
                # at exactly the stagger interval. One extra interval only.
                if in_tls and active[0] in in_tls and spare not in in_tls and not extended:
                    extended = True
                    continue
                extended = False
                spare.cancel()
                await asyncio.gather(spare, return_exceptions=True)
                active.pop()
                if claimed.done() or active[0].done():
                    winner = active[0]
                    break
            active.append(start())
        # Retire losing handshakes before handing response ownership across.
        for task in active:
            if task is not winner:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        response = await winner
        active.clear()
        return response
    finally:
        if active:
            for task in active:
                task.cancel()
            for result in await asyncio.gather(*active, return_exceptions=True):
                if isinstance(result, httpx.Response):
                    await result.aclose()


@asynccontextmanager
async def stream_get(client, url, headers, valid=None):
    if valid is None:
        async with client.stream("GET", url, headers=headers) as response:
            yield response
    else:
        response = await reconnect_get(client, url, headers, valid)
        try:
            yield response
        finally:
            await response.aclose()


class NoSpare(Exception):
    """A speculative read lost its route or slot. Leave the original alone."""


class Probe:
    """One authenticated read. Never carry a packet or reply between attempts."""

    def __init__(self, pool, delay):
        self.pool, self.delay = pool, delay
        self.first = None
        self.responded = False

    async def headers(self, _response):
        # A response, even a refusal or malformed one, is never a stall.
        self.responded = True

    async def wait_spare(self, first, budget):
        """Race the original reply against a busy sibling becoming idle."""
        if self.spare():
            return True
        pool = self.pool
        other = pool.standby if self.first is pool else pool
        if (not self.first or self.responded or pool.retired or first.done()
                or not other or not other.primary or not other.negotiated
                or time.monotonic() < pool.next_hedge):
            return False
        # No slot, dial, or packet is held by the waiter. A slow survey on
        # the second socket must never delay the original response.
        idle = asyncio.create_task(other.free.wait())
        try:
            await asyncio.wait((first, idle), timeout=budget, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not idle.done():
                idle.cancel()
                await asyncio.gather(idle, return_exceptions=True)
        return not first.done() and bool(self.spare())

    def spare(self):
        pool = self.pool
        if self.responded or not self.first or pool.retired or time.monotonic() < pool.next_hedge:
            return
        other = pool.standby if self.first is pool else pool
        if other and not other.primary and not other.opening:
            # Don't start a known multi-second dial within a 3s read budget.
            if other.idle() or max(pool.slow_until, pool.standby.slow_until) <= time.monotonic():
                return other


class Timings:
    """One route, one traffic class. Never keep trace arguments or URLs."""
    phases = {"connection.connect_tcp": "tcp", "connection.start_tls": "tls",
              "http11.receive_response_headers": "headers", "http2.receive_response_headers": "headers"}

    def __init__(self, latency=None):
        self.latency = latency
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
                    if self.latency is not None:
                        self.latency.append(self.samples[phase][-1])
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

    def __init__(self, context, *, capacity=2, lanes=None, fallback=None, keepalive=3, standby=False):
        limits = lanes or {None: capacity}
        capacity = sum(limits.values())
        self.secondary = Background(fallback, capacity=capacity - 1, keepalive=14) if fallback else None
        self.standby = Background(context, capacity=1, keepalive=14, standby=True) if fallback else None
        self.multiplex = standby or fallback is not None
        self.negotiated = False
        self.slow_until = 0
        self.demand_until = 0
        self.changed = asyncio.Event()
        self.lost = asyncio.Event()
        self.closing = None
        self.primary = 0
        self.recovery_streams = 0
        self.free = asyncio.Event()
        self.free.set()
        self.bootstrap = False
        self.pool = httpx.AsyncHTTPTransport(
            verify=context, retries=0, trust_env=False, http2=self.multiplex,
            # A survey starts every 5s, with up to 8s for a slow sibling.
            # Do not discard a working control connection between rounds.
            limits=httpx.Limits(max_connections=2 if fallback else capacity,
                                max_keepalive_connections=1 if fallback else capacity,
                                keepalive_expiry=14 if lanes else keepalive),
        )
        self.slots = {key: asyncio.BoundedSemaphore(limit) for key, limit in limits.items()}
        self.counts = {key: dict(limit=limit, requests=0, queued=0, cancelled=0, maxWaitMs=0, independent=0,
                                 standby=0, reuseWaits=0, maxReuseWaitMs=0)
                       for key, limit in limits.items()}
        # Recent HTTP/2 header waits are a route-local latency estimate.
        # Do not feed speculations, maintenance payloads or failures back in.
        self.latency = deque(maxlen=16)
        self.next_hedge = 0
        self.timings = {key: Timings(self.latency if key in (WARM, SURVEY, INTERACTIVE, RECOVERY) else None)
                        for key in limits if key}
        self.active = 0
        self.last_response = None
        self.fallback = fallback
        self.opening = set()
        self.assigning = asyncio.Lock()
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

    def probe(self):
        # Delayed hedging, limited to one additional probe per first hop.
        # Fast paths, unnegotiated transports and legacy hosts stay single.
        if (not self.standby or self.retired or not self.latency
                or not (self.negotiated or self.standby.negotiated)):
            return
        typical = median(self.latency)
        if typical < .09:
            return
        return Probe(self, min(.85, max(.25, 1.5 * typical + .04)))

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
        return lane != INTERACTIVE or bool(self.opening) or not self.negotiated

    def spare_needed(self):
        if not self.standby or self.demand_until <= time.monotonic() or self.standby.primary:
            return False
        return (not self.standby.idle() or time.monotonic() - (self.standby.last_response or 0) >= 8)

    def costly(self):
        # Pool inspection is only an optimization. Unknown transports keep
        # HTTPX's standard connection selection and independent fallback.
        return (self.standby is not None
                and time.monotonic() < max(self.slow_until, self.standby.slow_until, self.demand_until)
                and (self.negotiated or self.standby.negotiated)
                and hasattr(getattr(self.pool, "_pool", None), "connections"))

    def reuse(self, lane):
        # Prefer independent sockets. Never put two surveys together, so
        # each still leaves a stream available for an interactive probe.
        for pool in (self, self.standby):
            if not pool.primary and pool.idle():
                return pool
        if lane in (INTERACTIVE, RECOVERY):
            for pool in (self, self.standby):
                # A nonvoter may need two signed replies through the same
                # slow first hop. Pair only with a sibling recovery probe,
                # never a survey, page, preheat or foreground request.
                if (pool.primary == 1 and pool.negotiated and not pool.opening
                        and (lane == INTERACTIVE or pool.recovery_streams == 1)):
                    return pool
        if self.secondary.idle():
            return self.secondary

    async def select(self, lane, metrics, bootstrap, valid):
        if not self.standby or bootstrap:
            return self.secondary if self.independent(lane) else self
        if lane == WARM and self.spare_needed() and (self.primary or self.idle()):
            return self.standby
        costly = self.costly()
        if lane == MAINTENANCE and costly:
            # A log page may follow the warm probe that revealed the gap.
            # Use an idle socket, never queue behind another background read.
            if available := self.reuse(lane):
                return available

        def cold_probe():
            return lane == RECOVERY and self.opening and self.slots[WARM].locked() and not self.bootstrap

        def pending():
            return (self.primary or self.standby.primary) if costly else cold_probe()

        # The first control dial may outlast several entire recovery probes.
        # Share only the socket wait. A cold path must not block a survey or
        # foreground request, or activate standby without a negotiated H2 path.
        if cold_probe() or (costly and lane in (RECOVERY, SURVEY, INTERACTIVE)):
            available = self.reuse(lane)
            if costly and available is not self:
                self.demand_until = time.monotonic() + STANDBY_WINDOW
            if available:
                return available
            if lane != INTERACTIVE and pending():
                start = time.monotonic()
                metrics["reuseWaits"] += 1
                try:
                    async with asyncio.timeout(3 if lane == RECOVERY else 8):
                        while pending():
                            await self.changed.wait()
                            if self.retired or not valid():
                                raise httpx.RequestError("Peer route changed")
                            if available := self.reuse(lane):
                                return available
                finally:
                    metrics["maxReuseWaitMs"] = max(metrics["maxReuseWaitMs"],
                                                    round(1000 * (time.monotonic() - start)))
        return self.secondary if self.independent(lane) else self

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    async def handle_async_request(self, request):
        await guard_handshake(request)
        token = object()
        assigning = False

        def assigned():
            nonlocal assigning
            if assigning:
                assigning = False
                self.assigning.release()

        if self.multiplex:
            # httpcore 1.0.9 can assign two requests to one connecting H2
            # slot. If the dial fails, the pool drops it but the waiter can
            # redial on the detached object. Serialize only assignment, up
            # to the first send. Never hold this across a response or use
            # it for the independent HTTP/1.1 fallback.
            valid = request.extensions.pop("labtender.route_valid", None)
            previous = request.extensions["trace"]

            async def mark(name, info):
                if name in ("http2.send_connection_init.started", "http2.send_request_headers.started",
                            "http11.send_request_headers.started"):
                    assigned()
                if name == "connection.connect_tcp.started":
                    self.opening.add(token)
                    self.negotiated = False
                if name == "connection.start_tls.complete" and time.monotonic() - started >= SLOW_DIAL:
                    self.slow_until = time.monotonic() + SLOW_WINDOW
                if name == "http2.send_request_headers.complete" and self.bootstrap and token in self.opening:
                    # The pinned public warmup has already sent H2 headers.
                    # A foreground read need not pay a second TCP/TLS dial
                    # just because this first stream still awaits a reply.
                    self.opening.discard(token)
                    self.negotiated = True
                await previous(name, info)

            request.extensions["trace"] = mark
        try:
            if self.multiplex:
                await self.assigning.acquire()
                assigning = True
                if self.retired or (valid is not None and not valid()):
                    raise httpx.RequestError("Peer route changed")
                started = time.monotonic()
            response = await self.pool.handle_async_request(request)
        except anyio.EndOfStream as exc:
            # A peer can close while TLS is writing H2 headers. httpcore
            # maps EOF during reads and handshakes but not during a write.
            # Use the existing transport-loss path. Never retry the body.
            raise httpx.NetworkError("Peer stream ended", request=request) from exc
        finally:
            assigned()
            self.opening.discard(token)
        self.negotiated = response.http_version == "HTTP/2"
        if response.status_code == 200:
            self.last_response = time.monotonic()
        return response

    @asynccontextmanager
    async def keep_warm(self, probe):
        """Also work with paired hosts that still have a four-second keepalive."""
        async def maintain():
            while True:
                age = time.monotonic() - self.last_response if self.last_response is not None else float("inf")
                # Peers supporting H2 have an 18s keepalive. Leave bandwidth
                # for status on slow links. Check for new demand within 1s.
                slow_h2 = self.negotiated and self.costly()
                if (self.spare_needed() and not self.slots[WARM].locked() and
                        (self.primary or self.idle())):
                    await asyncio.sleep(await probe(False))
                elif slow_h2 and (self.primary or age < 6):
                    await asyncio.sleep(1)
                elif age < 2:
                    await asyncio.sleep(2 - age)
                elif self.secondary and (self.slots[WARM].locked() or self.primary and age < 5):
                    # A pending control read is already keeping this path active.
                    await asyncio.sleep(.25)
                else:
                    # One bounded, read-only probe. No speculative operations.
                    delay = await probe(age >= (12 if slow_h2 else 3))
                    await asyncio.sleep(delay)

        worker = asyncio.create_task(maintain())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    @asynccontextmanager
    async def borrow(self, timeout, valid, lane=None, *, bootstrap=False, probe=None):
        # Reserve capacity per class, but share *idle* authenticated TLS
        # sockets. A separate cold pool would lose the benefit of prewarming.
        slots, metrics = self.slots[lane], self.counts[lane]
        metrics["requests"] += 1
        waiting = slots.locked()
        if probe and lane == HEDGE and waiting:
            raise NoSpare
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
                    and not self.costly() and not self.standby.idle()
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
            if probe and lane == HEDGE:
                if probe.pool is not self or not (transport := probe.spare()):
                    raise NoSpare
                self.next_hedge = time.monotonic() + min(1., 2 * probe.delay)
                self.demand_until = time.monotonic() + STANDBY_WINDOW
            else:
                transport = await self.select(lane, metrics, bootstrap, valid)
                if probe and probe.pool is self:
                    probe.first = transport
            if transport is not self:
                metrics["independent"] += 1
            if transport is self.standby:
                metrics["standby"] += 1
            transport.primary += 1
            if lane == RECOVERY:
                transport.recovery_streams += 1
            transport.free.clear()
            if bootstrap and transport is self:
                self.bootstrap = True
            self.active += 1
            try:
                async def prepare(request):
                    if lane:
                        await self.timings[lane].attach(request)
                    if transport.multiplex:
                        request.extensions["labtender.route_valid"] = lambda: not self.retired and valid()

                hooks = {"request": [prepare]}
                if probe and probe.pool is self and lane in (INTERACTIVE, RECOVERY):
                    hooks["response"] = [probe.headers]
                async with httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False, event_hooks=hooks,
                                             follow_redirects=False, headers={"Accept-Encoding": "identity"}) as client:
                    yield client
            finally:
                if bootstrap and transport is self:
                    self.bootstrap = False
                transport.primary -= 1
                if lane == RECOVERY:
                    transport.recovery_streams -= 1
                if not transport.primary:
                    transport.free.set()
                self.notify()
                self.active -= 1
                if self.retired and not self.active:
                    await self.close_pools()
        finally:
            slots.release()

    def report(self):
        return {k: dict(self.counts[k], http2=t.http2, phases=t.report()) for k, t in self.timings.items()}

    async def _drain(self):
        try:
            await self.pool.aclose()
        finally:
            try:
                if self.secondary:
                    await self.secondary.retire()
            finally:
                if self.standby:
                    await self.standby.retire()

    async def close_pools(self):
        # httpcore detaches the whole inventory before its first await.
        # Retrying a cancelled close cannot recover those detached sockets.
        # Let one drain finish even through a second route cancellation,
        # then deliver cancellation to the caller. No detached workers.
        if self.closing is None:
            self.closing = asyncio.create_task(self._drain())
        cancelled = None
        while not self.closing.done():
            try:
                await asyncio.shield(self.closing)
            except asyncio.CancelledError as exc:
                cancelled = exc
        self.closing.result()
        if cancelled is not None:
            raise cancelled

    async def retire(self):
        self.retired = True
        self.notify()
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
        self.alarm = None

    def disarm(self):
        if self.alarm is not None:
            self.alarm.cancel()
            self.alarm = None

    def watch_gap(self, deadline, gap, retire_in, replace):
        """Keep draining a silent socket only while one new signed GET opens.

        The normal loss callback runs at the original deadline. A recovered
        stream has to return a *new* sample to reset this timer. Never let a
        completed replacement interrupt a later subscription or refresh age.
        """
        self.disarm()
        loop = asyncio.get_running_loop()

        def handoff(task):
            if (self.alarm is alarm and self.pending is task and not deadline.expired()
                    and not task.cancelled() and task.exception() is None):
                # Wake a silent reader. The existing timeout handler transfers
                # the response to the ordinary nonce and permission checks.
                deadline.reschedule(loop.time())

        def missing():
            if self.alarm is not alarm or deadline.expired():
                return
            try:
                if replace() and self.pending is not None:
                    self.pending.add_done_callback(handoff)
                    return
            except (OSError, KeyError, ValueError, TypeError):
                # A vanished pairing or signing failure must not buy time.
                pass
            deadline.reschedule(loop.time())

        deadline.reschedule(loop.time() + min(gap + 12, retire_in))
        alarm = self.alarm = loop.call_later(gap, missing)

    def verified(self):
        if self.warmup:
            self.warmup.ready.set()

    async def _open(self, client, url, headers, valid=None):
        async with asyncio.timeout(OVERLAY_DIAL):
            if valid is not None:
                response = await reconnect_get(client, url, headers, valid)
            else:
                response = await client.send(client.build_request("GET", url, headers=headers), stream=True)
            return response, headers

    def start(self, client, url, headers, *, valid=None):
        if self.pending is None:
            self.pending = asyncio.create_task(self._open(client, url, headers, valid))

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
    async def stream(self, client, url, headers, *, valid=None):
        if self.pending is None:
            async with stream_get(client, url, headers, valid) as response:
                try:
                    yield response, headers
                finally:
                    self.disarm()
        else:
            pending, self.pending = self.pending, None
            response, signed = await pending
            try:
                yield response, signed
            finally:
                self.disarm()
                await response.aclose()

    async def close(self):
        self.disarm()
        if self.warmup:
            await self.warmup.close()
            self.warmup = None
        if self.pending is not None:
            task, self.pending = self.pending, None
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, tuple):
                await result[0].aclose()
