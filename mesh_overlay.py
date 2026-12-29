"""Opportunistic public leaf hints for paired overlay connections.

The hint is only an input to the usual single-leaf trust store. No HTTP
response, proof, authorization or private TLS material survives a dial.
"""
import asyncio
import base64
import hashlib
import json
import secrets
import ssl
import time
from dataclasses import replace

import httpx

import lan_mesh
import mesh_http


INVALID_LEAF = (ValueError, ssl.SSLError, lan_mesh.InvalidSignature, lan_mesh.x509.DuplicateExtension,
                lan_mesh.UnsupportedAlgorithm, lan_mesh.x509.ExtensionNotFound, lan_mesh.x509.InvalidVersion,
                lan_mesh.x509.UnsupportedGeneralNameType)
MAX_DER = 2048


class PreconnectExpired(Exception):
    """The candidate TCP socket waited too long for a public leaf."""


async def certificate(ip):
    # No HTTP request, identifiers or signed material on this connection.
    bootstrap = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    bootstrap.check_hostname = False
    bootstrap.verify_mode = ssl.CERT_NONE
    async with asyncio.timeout(mesh_http.OVERLAY_DIAL):
        _, writer = await asyncio.open_connection(ip, lan_mesh.PORT, ssl=bootstrap)
        try:
            return writer.get_extra_info("ssl_object").getpeercert(True)
        finally:
            writer.close()


class Dial:
    """A single attempt belongs to one installation, interface and pairing."""

    def __init__(self, room, pk):
        self.room, self.pk = room, pk
        self.ip = room.overlay_target(pk)
        self.link = link = room.links[pk]
        self.key, self.local = room.key, room.here
        self.generation = room.network_generation
        self.fetch = self.bound = None
        self.pinned = asyncio.Event()
        scope = [room.state["host"], self.key.public_key().public_bytes_raw().hex(),
                 pk, link["owner"], link["node"], link["key"], link.get("group"),
                 link.get("cacheEpoch"), self.ip]
        self.scope = hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()

    def current(self):
        room = self.room
        return (self.generation == room.network_generation and self.local == room.here
                and room.key is self.key and room.links.get(self.pk) is self.link
                and room.overlay_target(self.pk) == self.ip and room.available
                and room.tls_enabled and room.direct.alive)

    def route(self, der):
        return lan_mesh.Route(None, self.ip, self.link["node"], self.link["key"],
                              hashlib.sha256(der).hexdigest(), lan_mesh.pinned(der), lan_mesh.pinned(der))

    def cached(self):
        hint = self.link.get("overlayTLS")
        if (not isinstance(hint, dict) or hint.get("scope") != self.scope
                or self.link.get("snapshotDenied")):
            return
        encoded = hint.get("leaf")
        if isinstance(encoded, str) and 0 < len(encoded) <= 4 * ((MAX_DER + 2) // 3):
            try:
                der = base64.b64decode(encoded, validate=True)
                if len(der) <= MAX_DER:
                    return self.route(der)
            except INVALID_LEAF:
                pass

    def remember(self, route, der):
        room = self.room
        peer = room.visible.get(self.pk)
        if not (peer and peer.direct is route and self.current() and room.can_snapshot(self.pk)
                and room.trusted(self.pk) and room.path and len(der) <= MAX_DER):
            return
        hint = dict(scope=self.scope, leaf=base64.b64encode(der).decode("ascii"))
        if hint == self.link.get("overlayTLS"):
            return
        # Preserve the identity of the live pairing, including pending reads.
        saved = room.state | {"links": room.links | {self.pk: self.link | {"overlayTLS": hint}}}
        try:
            room.persist(room.path, saved)
        except OSError:
            return
        self.link["overlayTLS"] = hint

    async def preconnect(self, request):
        """Overlap TCP setup with discovery. The TLS context starts empty.

        HTTPX awaits this httpcore trace *before* starting TLS. Even if a
        transport omits the trace, CERT_REQUIRED has no default roots and
        cannot send the challenge. Never install a second leaf in a context.
        """
        async def trace(name, info):
            if name != "connection.start_tls.started" or self.bound:
                return
            if not self.current() or self.pk in self.room.visible:
                raise OSError("Overlay changed")
            # Older listeners allow only four seconds for a TLS handshake.
            # Retire just the speculative TCP socket if discovery is slower.
            done, _ = await asyncio.wait([self.fetch], timeout=2)
            if not done:
                raise PreconnectExpired
            der = self.fetch.result()
            if info["ssl_context"] is not self.opening.context or not self.current():
                raise OSError("Overlay changed")
            lan_mesh.bind_leaf(self.opening.context, der)
            lan_mesh.bind_leaf(self.opening.control, der)
            self.bound = replace(self.opening, pin=hashlib.sha256(der).hexdigest())
            self.pinned.set()

        request.extensions["trace"] = trace

    async def discover(self):
        if self.link.get("snapshotDenied") or not self.room.returning_overlay(self.pk):
            return await certificate(self.ip)

        def valid():
            return (self.current() and not self.room.paused and self.pk not in self.room.visible
                    and not self.link.get("snapshotDenied"))

        return await mesh_http.race_handshake(lambda: asyncio.create_task(certificate(self.ip)), valid)

    async def connect(self, handoff):
        async def verify(route):
            if not self.current() or self.pk in self.room.visible:
                return
            if handoff and self.room.transport is None:
                await self.room.offer_connection(self.pk, route, self.link, dial=self)
            else:
                await self.room.probe_direct(route, dial=self)

        if route := self.cached():
            try:
                await verify(route)
                return
            except ssl.SSLCertVerificationError:
                # A rotated listener may require discovery. Never retry an
                # HTTP refusal, an invalid DIRECT proof or a timed-out request.
                if not self.current() or self.pk in self.room.visible:
                    return
        self.opening = lan_mesh.Route(None, self.ip, self.link["node"], self.link["key"],
                                      "", lan_mesh.empty_trust_store(), lan_mesh.empty_trust_store())
        self.fetch = asyncio.create_task(self.discover())
        try:
            try:
                await verify(self.opening)
            except PreconnectExpired:
                # There was no TLS request, HTTP response or authorization.
                # Use the ordinary pinned connection with the same discovery.
                self.bound = self.route(await self.fetch)
                await verify(self.bound)
            if self.bound:
                self.remember(self.bound, self.fetch.result())
        finally:
            self.fetch.cancel()
            await asyncio.gather(self.fetch, return_exceptions=True)
            self.fetch = None


class Warmup:
    """Prepare at most one idle control socket alongside a slow status dial.

    Only TCP and pinned TLS may overlap discovery. The second, public /hello
    can leave only after the first proof. It carries no membership payload,
    causes no introduction and can neither establish a route nor supply a vote.
    """

    TLS_WAITS = (3., 4.5)
    HANDOFF_GRACE = .75

    def __init__(self, dial, route, pool=None):
        self.dial, self.route = dial, route
        self.handshake = None
        self.ready = asyncio.Event()
        self.owns_pool = pool is None
        self.pool = pool or mesh_http.control_pool(route)
        self.worker = asyncio.create_task(self.prepare())

    def confirmed(self):
        """Release the public hello gate after verifying this exact route."""
        self.ready.set()
        # The status socket may have won on a replacement path while the
        # final speculative dial is still talking to the old network. Don't
        # let that unfinished TLS negotiation keep the HTTP/2 assignment
        # lock through the next survey. Never interrupt TCP or a sent read.
        if self.handshake:
            deadline, _ = self.handshake
            if deadline.when() is not None and not deadline.expired():
                stop = asyncio.get_running_loop().time() + self.HANDOFF_GRACE
                if stop < deadline.when():
                    deadline.reschedule(stop)

    async def before_send(self, request):
        trace = request.extensions["trace"]

        async def gate(name, info):
            if name == "connection.start_tls.started" and not self.route.pin:
                await asyncio.wait_for(self.dial.pinned.wait(), 2)
            if self.handshake:
                deadline, limit = self.handshake
                if name == "connection.start_tls.started":
                    deadline.reschedule(asyncio.get_running_loop().time() + limit)
                if name == "connection.start_tls.complete" or name.endswith(".send_request_headers.started"):
                    self.handshake = None
                    deadline.reschedule(None)
            if name in ("http11.send_request_headers.started", "http2.send_request_headers.started"):
                await asyncio.wait_for(self.ready.wait(), 10)
                dial = self.dial
                peer = dial.room.visible.get(dial.pk)
                if (not dial.current() or not peer or not dial.room.trusted(dial.pk)
                        or peer.direct is not (self.route if self.route.pin else dial.bound)
                        or not self.owns_pool and (dial.link.get("snapshotDenied")
                                                   or not dial.room.can_warm_control(dial.link))):
                    raise httpx.RequestError("Overlay changed")
            await trace(name, info)

        request.extensions["trace"] = gate

    async def prepare(self):
        # A fast path needs no speculative work. Use only one bounded slot.
        dial = self.dial
        # Don't double every refused TCP attempt on a disconnected link.
        # A slow relay still gets an overlapping control handshake.
        last = dial.room.quality.get(dial.pk, {})
        slow = self.pool.slow_until > time.monotonic()
        repeated = last.get("interrupted") or self.owns_pool and dial.room.overlay_retry(dial.pk)[0] >= 2
        await asyncio.sleep(.40 if repeated and not slow else .25)
        if self.ready.is_set() or not dial.current():
            return
        if not self.owns_pool and self.pool.primary and not self.pool.opening:
            return
        headers = {"x-lab-key": dial.key.public_key().public_bytes_raw().hex(),
                   "x-lab-node": dial.room.identity["nodeId"], "x-lab-nonce": secrets.token_hex(16)}
        try:
            async with (asyncio.timeout(mesh_http.OVERLAY_DIAL),
                        self.pool.borrow(mesh_http.OVERLAY_DIAL, dial.current, mesh_http.WARM, bootstrap=True) as client):
                # An earlier probe may have occupied the only WARM slot
                # at the instant of the cut. Recheck after acquiring it.
                if not self.owns_pool and (self.ready.is_set() or self.pool.idle()
                                           or self.pool.secondary and self.pool.secondary.idle()):
                    return
                client.event_hooks["request"].append(self.before_send)
                await self.hello(client, headers)
        except (httpx.HTTPError, OSError):
            pass

    async def hello(self, client, headers):
        # A replacement status socket can leave the original control pool
        # stranded in TLS. Retire only that speculative handshake, not a slow
        # TCP dial, an assigned HTTP/2 stream, or any sent request. This slot
        # is private until the route is proven. The outer budget never moves.
        dial = self.dial
        recover = (self.owns_pool and self.route.pin and not dial.link.get("snapshotDenied")
                   and dial.room.returning_overlay(dial.pk))
        for limit in (*self.TLS_WAITS, mesh_http.OVERLAY_DIAL) if recover else (None,):
            deadline = asyncio.timeout(None)
            try:
                async with deadline:
                    self.handshake = (deadline, limit) if limit else None
                    async with client.stream("GET", self.route.url("/hello"), headers=headers) as res:
                        if res.status_code != 200 or res.headers.get("content-encoding"):
                            return
                        size = 0
                        async for chunk in res.aiter_raw():
                            size += len(chunk)
                            if size > 16384:
                                return
                        return
            except TimeoutError:
                if (not deadline.expired() or not self.handshake or self.ready.is_set()
                        or not dial.current() or dial.link.get("snapshotDenied")
                        or not dial.room.can_warm_control(dial.link)):
                    return
            finally:
                self.handshake = None

    async def close(self):
        self.worker.cancel()
        await asyncio.gather(self.worker, return_exceptions=True)
        if self.owns_pool:
            await self.pool.retire()
