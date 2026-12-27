"""Private, on-link discovery and a mesh-only HTTPS listener.

Advertisements contain no URLs, account names, shared secrets or device data.
A beacon is only a hint. Before selecting a route, authenticate the server's
ephemeral TLS certificate against the paired installation key in Mesh.
"""

import asyncio
import base64
import contextlib
import copy
import hashlib
import ipaddress
import json
import socket
import ssl
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

import lan_discovery

PORT = 18742  # UDP discovery and TCP TLS, never the dashboard port
INTERVAL = 5
TTL = 18
MAX_CANDIDATES = 32
TLS_MARKER = "labtender.direct"


def interfaces(config):
    # Same on-link RFC1918 networks as the local "Add device" flow. Avoid
    # ambiguous overlapping NICs and point-to-point links.
    rows = lan_discovery.local_interfaces(config)
    return [
        (net, ip)
        for _, net, ip in rows
        if net.prefixlen <= 30 and sum(ipaddress.IPv4Address(ip) in subnet for _, subnet, _ in rows) == 1
    ]


def credentials(overlay=None):
    """The TLS key lives for one sharing session, separate from mesh.json."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Labtender direct")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=366))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .sign(key, hashes.SHA256())
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory(prefix="labtender-tls-") as folder:
        pem = Path(folder) / "cert.pem"
        pem.write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        ctx.load_cert_chain(pem)
        if overlay is not None:
            overlay.load_cert_chain(pem)
    return ctx, cert.public_bytes(serialization.Encoding.DER)


def empty_trust_store():
    # TLS cannot authenticate anything until bind_leaf installs the only leaf.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    return ctx


def bind_leaf(ctx, der):
    # A purpose-built trust store containing exactly one non-CA leaf. Its
    # SHA-256 is also bound into the X25519 hello, independent of DNS/IP.
    cert = x509.load_der_x509_certificate(der)
    if (
        ctx.verify_mode != ssl.CERT_REQUIRED or ctx.cert_store_stats()["x509"] != 0
        or cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        or cert.issuer != cert.subject
        or not isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
        or cert.public_bytes(serialization.Encoding.DER) != der
    ):
        raise ValueError
    cert.verify_directly_issued_by(cert)
    ctx.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(der))


def pinned(der):
    ctx = empty_trust_store()
    bind_leaf(ctx, der)
    return ctx


@dataclass(frozen=True)
class Route:
    source: str | None  # None lets the OS route a paired Surge connection
    ip: str
    node: str
    key: str
    pin: str
    context: ssl.SSLContext
    control: ssl.SSLContext | None = None

    def url(self, path):
        return f"https://{self.ip}:{PORT}/mesh/v1{path}"


class Discovery(asyncio.DatagramProtocol):
    def __init__(self, service):
        self.service = service

    def datagram_received(self, data, addr):
        if len(data) < 160 or len(data) > 1200:
            return
        self.service.receive(data, addr[0])


class Direct:
    def __init__(self, room, config, dispatch):
        self.room, self.config, self.dispatch = room, config, dispatch
        self.overlay = None
        self.forwarding = False
        self.nics = []
        self.der = b""
        self.pin = ""
        self.alive = False
        self.hints = {}
        self.rescan = asyncio.Event()
        self.probing = {}
        self.listeners = []
        self.multiplex = None
        self.sockets = []
        self.last_seen = {}
        self.round = 0
        self.failure = False

    def local(self, remote):
        try:
            ip = ipaddress.IPv4Address(remote)
        except ValueError:
            return
        for net, own in self.nics:
            if ip in net and str(ip) != own and ip not in (net.network_address, net.broadcast_address):
                return own

    def beacon(self):
        from mesh import public

        return json.dumps(
            [
                "Labtender-LAN/1",
                self.room.identity["nodeId"],
                public(self.room.key),
                base64.b64encode(self.der).decode(),
            ],
            separators=(",", ":"),
        ).encode()

    def receive(self, data, ip):
        from mesh import KEY, NODE, public

        room = self.room
        local = self.local(ip)
        now = time.monotonic()
        if (not local or not self.alive or not room.available or not room.lan_enabled
                or now < self.last_seen.get(ip, 0) + 1):
            return
        if len(self.last_seen) >= MAX_CANDIDATES and ip not in self.last_seen:
            return
        self.last_seen[ip] = now
        try:
            tag, node, key, encoded = json.loads(data)
            if (
                tag != "Labtender-LAN/1"
                or not NODE.fullmatch(node)
                or not KEY.fullmatch(key)
                or node == room.identity["nodeId"]
                or key == public(room.key)
            ):
                return
            link = next((v for v in room.links.values() if v["node"] == node), None)
            member = room.studio.indirect().get(node) if not link and room.search_until < now else None
            if ((not link and room.search_until < now and
                    (not member or not member.contact or member.contact["key"] != key))
                    or (link and link["key"] != key)):
                return
            der = base64.b64decode(encoded, validate=True)
            pin = hashlib.sha256(der).hexdigest()
            previous = self.hints.get(ip)
            if previous and (previous.node, previous.key, previous.pin) == (node, key, pin):
                route = previous
            else:
                route = Route(local, ip, node, key, pin, pinned(der))
        except (
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
            x509.ExtensionNotFound,
            x509.DuplicateExtension,
            x509.InvalidVersion,
            x509.UnsupportedGeneralNameType,
            InvalidSignature,
            UnsupportedAlgorithm,
        ):
            return
        if ip in self.probing:
            return
        self.hints[ip] = route
        if not link and room.search_until < now:
            return
        task = asyncio.create_task(room.probe_direct(route))
        self.probing[ip] = task
        task.add_done_callback(lambda _: self.probing.pop(ip, None))

    async def incoming(self, scope, receive, send):
        from starlette.responses import Response

        dest, port = scope["server"]
        if (
            self.alive
            and scope["type"] == "http"
            and scope["scheme"] == "https"
            and scope["path"].startswith("/mesh/v1/")
            and port == PORT
            and self.room.tls_enabled
            and (self.room.lan_enabled and self.local(scope["client"][0]) == dest or self.overlay_client(scope))
        ):
            return await self.dispatch(dict(scope, **{TLS_MARKER: self.pin}), receive, send)
        await Response(status_code=403)(scope, receive, send)

    def forwarded(self, scope):
        return bool(self.room.tailscale_proxy and self.room.surge_ip
                    and scope["server"][0] == scope["client"][0] == "127.0.0.1"
                    and scope["server"][1] == PORT)

    def overlay_client(self, scope):
        if self.forwarded(scope):
            return True
        from mesh import NET
        try:
            return bool(self.overlay and self.room.tail and self.room.tail.ip == self.overlay
                        and scope["server"][0] == self.overlay
                        and ipaddress.IPv4Address(scope["client"][0]) in NET)
        except ValueError:
            return False

    async def open(self):
        loop = asyncio.get_running_loop()
        import mesh_h2
        overlay = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        overlay.minimum_version = ssl.TLSVersion.TLSv1_2
        overlay.set_alpn_protocols(["h2", "http/1.1"])
        ctx, self.der = await asyncio.to_thread(credentials, overlay)
        self.pin = hashlib.sha256(self.der).hexdigest()
        config = uvicorn.Config(
            self.incoming,
            interface="asgi3",
            lifespan="off",
            access_log=False,
            proxy_headers=False,
            ws="none",
            log_config=None,
            limit_concurrency=48,
            timeout_keep_alive=18,
        )
        config.load()
        # Keep the ordinary LAN listener's short idle budget. All listeners
        # continue to share the same upper bound on server connections.
        local_config = copy.copy(config)
        local_config.timeout_keep_alive = 4
        state = uvicorn.Server(config).server_state
        self.multiplex = mesh_h2.Listener(self.incoming, config, state)
        # In overlay-only mode never bind the campus interface or a UDP
        # discovery socket. The macOS loopback listener is for Surge.
        local = self.nics if self.room.lan_enabled else []
        extra = [(None, self.overlay)] if self.overlay else []
        self.forwarding = sys.platform == "darwin" and bool(local or self.room.tailscale_proxy)
        if (self.forwarding
                and not any(ip == "127.0.0.1" for _, ip in local + extra)):
            extra.append((None, "127.0.0.1"))
        def local_protocol():
            return local_config.http_protocol_class(config=local_config, server_state=state, app_state={})

        for network, ip in local + extra:
            try:
                server = await loop.create_server(
                    self.multiplex.protocol if network is None else local_protocol,
                    ip,
                    PORT,
                    ssl=overlay if network is None else ctx,
                    ssl_handshake_timeout=12 if network is None else 4,
                    ssl_shutdown_timeout=1 if network is None else None,
                )
                self.listeners.append(server)
                if network is None:
                    continue
                tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    tx.bind((ip, 0))
                    tx.setblocking(False)
                except OSError:
                    tx.close()
                    server.close()
                    self.listeners.remove(server)
                    raise
                self.sockets.append((tx, network))
            except OSError:
                continue
        if (not self.listeners and not self.room.outbound_overlay) or (local and not self.sockets):
            raise OSError("Mesh port unavailable")
        if local:
            rx, _ = await loop.create_datagram_endpoint(lambda: Discovery(self), local_addr=("0.0.0.0", PORT))
            self.listeners.append(rx)
        if not self.room.tls_enabled or local != (self.nics if self.room.lan_enabled else []):
            self.stop()
            return
        self.alive = True
        self.failure = False
        self.round = time.monotonic()
        self.room.wake.set()

    def stop(self):
        self.alive = False
        self.pin = ""
        for item in self.listeners:
            item.close()
        if self.multiplex:
            self.multiplex.stop()
        for tx, _ in self.sockets:
            tx.close()
        self.sockets.clear()
        self.listeners.clear()
        self.last_seen.clear()
        self.hints.clear()
        for task in self.probing.values():
            task.cancel()

    async def close(self):
        tasks = list(self.probing.values())
        self.stop()
        if listener := self.multiplex:
            self.multiplex = None
            tasks.append(listener.drain())
        await asyncio.gather(*tasks, return_exceptions=True)
        self.room.clear_direct()

    async def run(self):
        try:
            while True:
                self.rescan.clear()
                try:
                    nics = await asyncio.to_thread(interfaces, self.config)
                    if (
                        nics != self.nics
                        or (self.alive and sys.platform == "darwin"
                            and self.forwarding != bool((nics and self.room.lan_enabled) or self.room.tailscale_proxy))
                        or self.overlay != (self.room.tail.ip if self.room.tail else None)
                        or not self.room.tls_enabled
                        or time.monotonic() - self.round > 180 * 86400
                    ):
                        if self.alive or self.listeners:
                            await self.close()
                        self.nics = nics
                        self.overlay = self.room.tail.ip if self.room.tail else None
                        if not nics or not self.room.tls_enabled:
                            self.failure = False
                    self.room.refresh_routes()
                    usable = ((self.nics and self.room.lan_enabled) or self.overlay
                              or self.room.outbound_overlay or self.room.tailscale_proxy)
                    if usable and self.room.available and self.room.tls_enabled:
                        if not self.alive:
                            await self.open()
                    if self.sockets and self.alive and self.room.available and self.room.lan_enabled:
                        data = self.beacon()
                        for tx, net in self.sockets:
                            with contextlib.suppress(OSError):
                                tx.sendto(data, (str(net.broadcast_address), PORT))
                        self.last_seen = {
                            k: v for k, v in self.last_seen.items() if time.monotonic() - v < TTL
                        }
                        self.hints = {k: v for k, v in self.hints.items() if k in self.last_seen}
                except (OSError, ValueError, RuntimeError):
                    self.failure = True
                    await self.close()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.rescan.wait(), INTERVAL)
        finally:
            await self.close()
