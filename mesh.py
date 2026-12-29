"""Paired LAN and Tailscale links with authenticated studio device forwarding."""
import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import ssl
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response, StreamingResponse

import compute
import host_plugins
import lan_mesh
import mesh_feed
import mesh_http
from mesh_http import transport_loss
import mesh_overlay
import view_cache
import studio_queue_view
import studio_mesh as studio
import studio_members
import studio_store
import studio_chat
import studio_telemetry
import device_support
from shared_devices import START_LOCK
import peer_details
from new_jobs import read_upload
from jobs import LIMIT

FEED = "application/vnd.labtender.status-stream"
COMPACT = "application/vnd.labtender.overview+zlib"
OVERLAY = "labtender.overlay"
NET = ipaddress.IPv4Network("100.64.0.0/10")
PORT = 8080
PREFIX = "/mesh/v1"
OVERVIEW = "/api/v1/overview"
INTRODUCE = "/membership/proof"
REPORT = "/api/v1/studio-report/source"
TEMPLATES = "/manage/shared-templates"
TUNNEL = "labtender.mesh"
CALLER = "labtender.peer"
BACKUP = "/manage/replica/manifest"
STUDIO = "/manage/replica/studio"
SUPPLY = "/manage/replica/supply"
LIBRARY = "/manage/replica/library"
PURGED = "/manage/replica/deletions"
DATASET = "/manage/dataset/shared"
BLOCK = re.compile(r"/manage/replica/[a-f0-9]{64}/[0-9]{1,8}")


def replica_path(path):
    return path in (BACKUP, STUDIO, SUPPLY, LIBRARY, PURGED) or BLOCK.fullmatch(path) is not None


MAX_PEERS = 12
MAX_AGE = 25
TOKEN = re.compile("[a-zA-Z0-9_-]{1,96}")
NODE = re.compile("[a-f0-9]{32}")
KEY = re.compile("[a-f0-9]{64}")
READ = re.compile(
    r"/api/v1/(?:overview|files|materials|print-timeline|print-history(?:/[0-9]+(?:/archive(?:/(?:info|cover|top|paths|download))?)?)?"
    r"|devices/[a-zA-Z0-9_-]+/(?:live|job/[0-9a-f]{24}/timeline|(?:job/[0-9a-f]{24}|queue/[0-9]+)(?:/(?:info|cover|top|paths))?))"
)
FILE_DOWNLOAD = re.compile(r"/manage/files/(?:job/[a-zA-Z0-9_-]+/[a-f0-9]{24}|queue/[a-zA-Z0-9_-]+/[0-9]+|(?:staged|filed)/[a-f0-9]{64})/download")
WRITE = re.compile(
    r"/manage/(?:light|sound|speed|jobs/(?:upload|discard|paths|photo/start)"
    r"|reprint/(?:queue|prepare|start|bed(?:/(?:label|discard))?))"
)
UPLOAD = "/manage/jobs/upload"
LOCAL_STAGE = "/manage/files/local-stage"
STAGED_PREVIEW = re.compile(r"/manage/files/staged/[a-f0-9]{64}/[1-9][0-9]{0,3}(?:/(?:cover|top|paths))?")
TASK_ASSET = re.compile(r"(/api/v1/(?:print-history/[0-9]+/archive|devices/[a-zA-Z0-9_-]+/(?:queue/[0-9]+|job/[a-f0-9]{24})))"
                        r"(?:/(info|cover|top|paths|download))?")


# A signed operation namespace carries MCP provenance across every hop.
# Browser routes may not opt into it by passing a header or URL.
AGENT = "/agent-v1"

def agent_operation(method, path):
    if method == "GET":
        if path in ("/api/v1/files", "/manage/compute"):
            return True
        if re.fullmatch(r"/manage/(?:compute/jobs/[a-f0-9]{32}|files/library/[a-f0-9]{64}/[1-9][0-9]{0,3})/download", path):
            return True
        return bool(re.fullmatch(
            r"/api/v1/(?:devices/[A-Za-z0-9_-]{1,64}(?:/snapshot)?|print-history(?:/[0-9]+/archive/cover)?)", path))
    if method == "POST" and re.fullmatch(r"/manage/compute/jobs/[a-f0-9]{32}", path):
        return True
    return method == "POST" and path in {
        "/manage/jobs/upload", "/manage/jobs/discard", "/manage/jobs/photo/start",
        "/manage/reprint/prepare", "/manage/reprint/bed", "/manage/reprint/start",
        "/manage/reprint/queue", "/manage/reprint/queue/change",
    }


HOST_ROUTE = re.compile(r"/manage/host/([a-f0-9]{32})/([a-z-]+)")
HOST_READ = {"plugins", "control", "software", "devices"}
HOST_WRITE = {"plugins", "network", "software", "node", "save", "test", "enable", "disable", "remove"}


def host_operation(method, path):
    match = HOST_ROUTE.fullmatch(path)
    return bool(match and match[2] in {"GET": HOST_READ, "POST": HOST_WRITE}.get(method, ()))


# Only signed member-to-member metadata replication may use these extra reads.
REPLICA_GET = {REPORT, "/api/v1/files", "/api/v1/materials", "/api/v1/print-timeline", "/api/v1/print-history"}


def device_operation(method, path):
    if host_operation(method, path):
        return True
    if path.startswith(AGENT):
        return agent_operation(method, path[len(AGENT):])
    """Only device views, actions and duplicate-printer leases can cross a bridge."""
    if method == "GET":
        return bool((READ.fullmatch(path) and path not in (OVERVIEW, "/api/v1/files"))
                    or FILE_DOWNLOAD.fullmatch(path) or STAGED_PREVIEW.fullmatch(path))
    return method == "POST" and bool(WRITE.fullmatch(path) or path == START_LOCK)


def is_upload(path):
    return path in (UPLOAD, AGENT + UPLOAD, "/manage/history-links/upload") or bool(host_plugins.JOB.fullmatch(path) or compute.WORK_ID.fullmatch(path))


def member_rpc(method, path):
    return (method == "POST" and path == studio_store.RPC) or compute.permitted(method, path)


def permitted(method, path):
    if host_operation(method, path):
        return True
    if path.startswith(AGENT):
        return agent_operation(method, path[len(AGENT):])
    # Only direct paired administrators can review or attach an archive.
    # No MCP, generic file writes, printer actions or multi-hop relay.
    if method in ("GET", "POST") and re.fullmatch(r"/manage/history-links/[1-9][0-9]{0,18}/feeds", path):
        return True
    if method == "GET" and path in ("/manage/history-links", "/manage/history-links/costs"):
        return True
    if method == "POST" and path in ("/manage/history-links/inspect",
                                     "/manage/history-links/upload",
                                     "/manage/history-links/confirm"):
        return True
    if host_plugins.permitted(method, path) or member_rpc(method, path):
        return True
    if method == "GET":
        return bool(path in (REPORT, "/manage/material-prices", "/manage/material-purchases", "/manage/studio-directories", "/manage/roll-weights", "/manage/branding") or READ.fullmatch(path) or FILE_DOWNLOAD.fullmatch(path)
                    or STAGED_PREVIEW.fullmatch(path) or path == TEMPLATES or replica_path(path))
    return bool(method == "POST" and (WRITE.fullmatch(path) or path in (studio_chat.SYNC, LOCAL_STAGE, START_LOCK, DATASET)))


def cached_status(path):
    # The network reader writes this in a directory the web service cannot modify.
    try:
        with path.open("rb") as f:
            age = time.time() - os.fstat(f.fileno()).st_mtime
            if 0 <= age <= 16:
                value = json.load(f)
                if isinstance(value, dict):
                    return value
    except (OSError, ValueError):
        pass
    return {}


def tail_status():
    if os.name == "nt":
        return cached_status(Path(__file__).resolve().parents[1] / "network" / "status.json")
    exe = "tailscale"
    if sys.platform == "darwin":
        exe = next((p for p in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                                Path.home() / "Applications/Tailscale.app/Contents/MacOS/Tailscale",
                                "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale")
                    if Path(p).is_file()), exe)
    try:
        raw = subprocess.check_output(
            [str(exe), "status", "--json"], timeout=4, stderr=subprocess.DEVNULL,
            env=dict(os.environ, TAILSCALE_BE_CLI="1") if sys.platform == "darwin" else None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def surge_ready():
    """Only read the local proxy's readiness. It is never a peer or inbound identity."""
    if sys.platform != "darwin":
        return False
    exe = Path("/Applications/Surge.app/Contents/Applications/surge-cli")
    if not exe.is_file():
        return False

    def query(*args):
        raw = subprocess.check_output([str(exe), "--raw", *args], timeout=3,
                                      stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return json.loads(raw)

    try:
        names = query("dump", "policy").get("proxies")
        if not isinstance(names, list):
            return False
        names = [n for n in names if isinstance(n, str) and 0 < len(n) <= 128
                 and not n.startswith("-") and n.isprintable()
                 and ("tailscale" in n.casefold() or n.casefold() == "ts")]
        for name in sorted(names, key=lambda n: n != "Tailscale")[:4]:
            result = query("proxy-runtime-status", name)
            if result.get("type") == "Tailscale" and result.get("tailscale", {}).get("state") == "ready":
                ip = result["tailscale"].get("selfIPv4")
                return ip if isinstance(ip, str) and ipaddress.IPv4Address(ip) in NET else True
    except (OSError, AttributeError, TypeError, ValueError, RecursionError, subprocess.SubprocessError):
        pass
    return False


@dataclass(frozen=True)
class Machine:
    id: str
    owner: str
    ip: str
    name: str
    direct: lan_mesh.Route | None = None

    @property
    def overlay(self):
        return self.direct is not None and self.direct.source is None

    @property
    def connect_timeout(self):
        return 15 if self.overlay else 4


@dataclass(frozen=True)
class Opening:
    peer: Machine
    link: dict
    local: Machine
    pool: mesh_http.Background
    claimed: asyncio.Event
    warmup: mesh_overlay.Warmup | None = None

    def available(self, peer, link, local):
        return self.peer is peer and self.link is link and self.local == local and not self.claimed.is_set()


def machine(row):
    if not isinstance(row, dict) or row.get("Online") is False:
        return None
    key, owner = row.get("ID"), row.get("UserID")
    if not isinstance(key, str) or not TOKEN.fullmatch(key) or not owner:
        return None
    for ip in row.get("TailscaleIPs") or ():
        if isinstance(ip, str) and ":" not in ip and ipaddress.IPv4Address(ip) in NET:
            return Machine(key, str(owner), ip, str(row.get("HostName") or key)[:64])
    return None


def topology(status, interfaces):
    """Use the live OS destination and stable Tailscale machine IDs, never a user URL."""
    try:
        if status.get("BackendState") != "Running":
            return None, {}
        here = machine(status["Self"])
        if not here or here.ip not in interfaces:
            return None, {}
        visible = {}
        ips = {here.ip}
        for raw in status["Peer"].values():
            peer = machine(raw)
            if not peer:
                continue
            if peer.id in visible or peer.id == here.id or peer.ip in ips:
                return None, {}
            ips.add(peer.ip)
            visible[peer.id] = peer
        return here, visible
    except (AttributeError, KeyError, ValueError, TypeError):
        return None, {}


def public(key):
    return key.public_key().public_bytes_raw().hex()


def proof(private, remote, sender, receiver, method, path, query, filename, stamp, digest):
    # Separate directional keys and bind every request to both installations.
    shared = private.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(remote)))
    material = json.dumps(["labtender/1", sender, receiver], separators=(",", ":")).encode()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=material).derive(shared)
    fields = json.dumps([method, path, query, filename, stamp, digest], separators=(",", ":"))
    return hmac.digest(key, fields.encode(), "sha256").hex()


def identify(host, node):
    return [host.id, host.owner, node]


def expand_overview(data):
    limit = 2 * 1024**2 + studio.MAX_BYTES
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(data, limit + 1)
    except zlib.error as exc:
        raise ValueError("Invalid overview") from exc
    if len(raw) > limit or not decoder.eof or decoder.unused_data:
        raise ValueError("Invalid overview size")
    return raw


def encode_status(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _changed_fields(old, data):
    # Replace arrays atomically, except for devices with stable order and identity.
    changes = {k:v for k,v in data.items() if k not in old or old[k] != v}
    packet = dict(changes=changes, removed=sorted(old.keys()-data.keys()))
    if "devices" in changes and [d["id"] for d in old["devices"]] == [d["id"] for d in data["devices"]]:
        changes.pop("devices")
        packet["rows"] = [[i, {k:v for k,v in b.items() if k not in a or a[k]!=v}, sorted(a.keys()-b.keys())]
                          for i,(a,b) in enumerate(zip(old["devices"],data["devices"])) if a!=b]
    return packet


def status_delta(old, data, seq, *, relay=False):
    packet = dict(seq=seq, **_changed_fields(old, data))
    if relay and "studio" in packet["changes"] and "studio" in old:
        before, after = old["studio"], data["studio"]
        # Reuse the device patch format one level down. New paths, keys
        # and membership changes always replace the entire directory.
        def layout(value):
            return [(host["path"], host["seal"]) for host in value["hosts"]]
        if (before.keys() == after.keys() == {"version", "hosts"}
                and before["version"] == after["version"] and layout(before) == layout(after)):
            packet["changes"].pop("studio")
            packet["hosts"] = [[i, _changed_fields(a, b)] for i, (a, b)
                               in enumerate(zip(before["hosts"], after["hosts"])) if a != b]
    return packet


class StatusEncoder:
    """One independent baseline per stream, with periodic full checkpoints."""
    def __init__(self, delta, *, relay=False):
        self.relay = relay
        self.delta = delta
        self.base = None
        self.seq = 0

    def encode(self, data):
        raw = encode_status(data)
        if not self.delta:
            return raw
        # Detach nested queues and readings that can change between samples.
        current = json.loads(raw)
        if self.seq % 60 and self.base.get("viewScope") == current.get("viewScope"):
            packet = status_delta(self.base, current, self.seq, relay=self.relay)
        else:
            packet = dict(seq=self.seq, full=current)
        self.base = current
        self.seq += 1
        return encode_status(packet)


def merge_status(old, packet, seq):
    if packet["seq"] != seq:
        raise ValueError("Status gap")
    if "full" in packet:
        return packet["full"]
    if old is None:
        raise ValueError("Missing baseline")
    data = _merge_fields(old, packet)
    if "hosts" in packet:
        hosts = list(data["studio"]["hosts"])
        data["studio"] = dict(data["studio"], hosts=hosts)
        for i, changes in packet["hosts"]:
            if type(i) is not int or not 0 <= i < len(hosts):
                raise ValueError("Unknown host")
            hosts[i] = _merge_fields(hosts[i], changes)
    return data


def _merge_fields(old, packet):
    data = old | packet["changes"]
    for k in packet["removed"]:
        del data[k]
    if "rows" in packet:
        rows = data["devices"] = list(data["devices"])
        for i, fields, removed in packet["rows"]:
            if not 0 <= i < len(rows):
                raise ValueError("Unknown device")
            rows[i] = rows[i] | fields
            for k in removed:
                del rows[i][k]
    return data


async def status_frames(response, delta=False):
    base, seq = None, 0
    pending = bytearray()
    async for chunk in response.aiter_bytes():
        pending.extend(chunk)
        while len(pending) >= 4:
            n = int.from_bytes(pending[:4], "big")
            if not 0 < n <= 2 * 1024**2 + studio.MAX_BYTES:
                raise ValueError("Invalid status frame")
            if len(pending) < 4 + n:
                break
            raw = expand_overview(pending[4:4+n])
            if delta:
                base = merge_status(base, json.loads(raw), seq)
                seq += 1
                raw = encode_status(base)
                if len(raw) > 2 * 1024**2 + studio.MAX_BYTES:
                    raise ValueError("Oversize snapshot")
            yield raw
            del pending[:4+n]
    if pending:
        raise ValueError("Incomplete status frame")


class ReplicaInterrupted(HTTPException):
    """Retry a transport interruption, never a bad reply or invalid digest."""


class RpcInterrupted(HTTPException):
    """An interrupted workspace exchange, distinct from a peer's HTTP response."""


class Mesh:
    def __init__(self, path, identity, persist, transport=None):
        self.path, self.identity, self.persist = path, identity, persist
        self.transport = transport
        self.tail, self.tail_peers = None, {}
        self.direct = None
        self.routes, self.aliases, self.backoff = {}, {}, {}
        self.network_generation = 0
        self.dialing, self.overlay_failures = {}, {}
        self.files = None
        self.shared = None
        self.center = None
        self.plugins = None
        self.capabilities = {}
        self.state = json.loads(path.read_bytes()) if path and path.exists() else {}
        self.trial_until = 0
        self.trial_timer = None
        # An unfinished trial never survives process restart.
        if "networkTrial" in self.state:
            self.state = self.original_network()
            self.persist(self.path, self.state)
        self.key = X25519PrivateKey.from_private_bytes(bytes.fromhex(self.state["secret"])) if self.state else None
        self.here, self.visible, self.backend = None, {}, None
        self.last = self.search_until = 0
        self.found = {}
        self.seen = {}
        self.snapshots = {}
        self.quality = {}
        self.feed = mesh_feed.Feed()
        self.background = {}
        self.overlay_cadences = {}
        self.openings = {}
        self.live_readings = None
        self.passive = studio_telemetry.Relay(self)
        self.writing = {}
        self.views = view_cache.Views(self, path.parent if path else None)
        self.details = {}
        self.replication = None
        self.reachable = {}
        self.next_search = 0
        self.next_alias_search = 0
        self.offset = 0
        self.wake = asyncio.Event()
        self.pending = asyncio.Semaphore(6)
        self.overlay_slots = asyncio.Semaphore(6)
        self.prices = self.weights = None
        self.branding = None
        self.chat = studio_chat.Board(self)
        self.studio = studio.Directory(self)
        self.workspace = studio_members.Membership(self)
        self.studio.revoked.update(v["node"] for v in self.links.values() if v.get("snapshotDenied"))
        self.surge_until = 0
        self.surge_ip = None
        self.reverse_hints = {}
        self.contacts = {}
        self.shortcuts = {}
        self.next_attempt = {}
        self.shortcut_slots = asyncio.Semaphore(3)

    @property
    def tailscale_proxy(self):
        if not self.tail and time.monotonic() < self.surge_until:
            return "Surge"

    async def refresh_proxy(self):
        result = await asyncio.to_thread(surge_ready)
        previous = self.surge_ip
        self.surge_ip = result if isinstance(result, str) else None
        self.surge_until = time.monotonic() + 90 if result else 0
        if self.direct and previous != self.surge_ip:
            if previous and self.surge_ip:
                self.uplink_changed()
            self.direct.rescan.set()
            self.refresh_routes()
            self.wake.set()

    def overlay_candidate(self, ip):
        # The OS chooses the outbound route. A hint grants no access:
        # TLS pinning and a fresh challenge still bind the installation.
        try:
            return (isinstance(ip,str) and ipaddress.IPv4Address(ip) in NET
                    and ip != self.surge_ip and (not self.tail or ip != self.tail.ip))
        except ValueError:
            return False

    def overlay_target(self, pk):
        link = self.links.get(pk)
        if not link:
            return None
        hint = self.reverse_hints.get(pk)
        if hint and hint[0] is link and hint[1] > time.monotonic() and self.overlay_candidate(hint[2]):
            return hint[2]
        ip = link.get("overlay")
        return ip if self.overlay_candidate(ip) else None

    @property
    def outbound_overlay(self):
        return any(self.overlay_target(pk) for pk in self.links)

    @property
    def links(self):
        return self.state.get("links", {})

    @property
    def identity_mismatch(self):
        return bool(self.workspace.invalid or self.key and self.here
                    and self.state["host"] != identify(self.here, self.identity["nodeId"]))

    @property
    def available(self):
        return bool(self.key and self.here and not self.identity_mismatch and time.monotonic() - self.last < MAX_AGE)

    def update(self, here, visible, backend=None):
        was_available = self.available
        self.backend, self.last = backend, time.monotonic()
        if self.direct and (not was_available or self.tail != here):
            self.direct.rescan.set()
        self.tail, self.tail_peers = here, visible
        self.aliases = {k: v for k, v in self.aliases.items() if visible.get(k) == v[0]}
        self.refresh_routes()
        if not was_available and self.available:
            self.wake.set()

    def uplink_changed(self):
        """Invalidate only overlay attempts, not the LAN or durable views."""
        if not self.tls_enabled:
            return
        self.direct.rescan.set()
        self.network_generation += 1
        self.overlay_failures.clear()
        for pk, (peer, _) in list(self.routes.items()):
            if peer.overlay:
                del self.routes[pk]
        self.refresh_routes()
        self.wake.set()

    def remember_overlay(self, pk, ip):
        if not isinstance(ip, str) or not ip or self.links[pk].get("overlay") == ip:
            return
        try:
            if ipaddress.IPv4Address(ip) not in NET:
                return
            new = self.state | {"links": self.links | {pk: self.links[pk] | {"overlay": ip}}}
            self.persist(self.path, new)
            self.links[pk]["overlay"] = ip
        except (ValueError, OSError):
            return

    def overlay_retry(self, pk):
        retry = self.overlay_failures.get(pk)
        if retry and retry[0].current() and pk not in self.visible:
            return retry[1], retry[2]
        self.overlay_failures.pop(pk, None)
        return 0, 0

    def retry_interval(self, pk, failures, elapsed):
        # A cached address is a dial hint only. Forgetting a machine at
        # route expiry must not also forget when it was last authenticated.
        link = self.links.get(pk)
        if not link or link.get("snapshotDenied"):
            return mesh_feed.retry_delay(failures, None)
        last = self.quality.get(pk, {}).get("seen")
        urgent = self.center and self.center.recovery.urgent(pk)
        # A string of immediate refusals needs a quiet interval of its own.
        # Keep real, slower setup work inside the backoff budget.
        if failures >= 4 and elapsed < .5:
            elapsed = 0
        recovery = self.center.recovery if urgent else None
        return mesh_feed.retry_delay(failures, last, urgent=urgent, elapsed=elapsed,
                                     starting=last is None and recovery and recovery.starting(pk),
                                     lost_quorum=recovery and recovery.returning(pk, window=600),
                                     search_budget=recovery and recovery.search_budget(pk))

    def returning_overlay(self, pk):
        last = self.quality.get(pk, {}).get("seen")
        if not self.center:
            return False
        recovery = self.center.recovery
        if last is not None and recovery.urgent(pk):
            age = time.monotonic() - last
            if age < 180 or age < 600 and recovery.returning(pk, window=600):
                return True
        return recovery.search_budget(pk) is not None

    async def probe_overlay(self, pk, handoff=False):
        ip = self.overlay_target(pk)
        if (not ip or not self.available or not self.tls_enabled or not self.direct.alive
                or pk in self.visible or self.backoff.get(ip, 0) > time.monotonic()):
            return
        attempt = mesh_overlay.Dial(self, pk)
        self.dialing[pk] = attempt
        started = time.monotonic()
        try:
            try:
                async with self.overlay_slots:
                    if not attempt.current() or pk in self.visible:
                        return
                    await attempt.connect(handoff)
            except (OSError, *mesh_overlay.INVALID_LEAF):
                pass
            if attempt.current():
                elapsed = time.monotonic() - started
                self.feed.timing.mark("dial", attempt.link["node"], stamp=time.time() - elapsed, age=elapsed,
                                      error=None if self.trusted(pk) else "unavailable")
            if pk not in self.visible and attempt.current():
                failures = min(5, self.overlay_retry(pk)[0] + 1)
                # Quick initial recovery, then equal jitter for sleeping hosts.
                delay = self.retry_interval(pk, failures, elapsed)
                self.overlay_failures[pk] = attempt, failures, time.monotonic() + delay
            else:
                self.overlay_failures.pop(pk, None)
        finally:
            if self.dialing.get(pk) is attempt:
                del self.dialing[pk]
                self.wake.set()

    def can_warm_control(self, link):
        return (link.get("group") and self.center and self.center.channel
                and not self.center.problem and self.center.log is self.workspace.log
                and self.center.log.group == link["group"])

    async def offer_connection(self, pk, route, link, *, dial=None):
        """Hand only the pinned /hello socket to its matching status monitor."""
        # One live feed, plus one replacement with room for its spare handshake.
        pool = mesh_http.Background(route.context, capacity=3)
        claimed = asyncio.Event()
        local = self.here
        warmup = mesh_overlay.Warmup(dial, route) if dial and self.can_warm_control(link) else None
        try:
            await self.probe_direct(route, transport=pool, dial=dial)
            if dial and not route.pin:
                route = dial.bound
            peer = self.visible.get(pk)
            if (not route or not peer or peer.direct is not route or self.links.get(pk) is not link
                    or self.here != local or not self.trusted(pk) or pk in self.openings):
                return
            self.openings[pk] = Opening(peer, link, local, pool, claimed, warmup)
            if warmup:
                warmup.confirmed()
            try:
                self.wake.set()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(claimed.wait(), 2.8)
            finally:
                self.openings.pop(pk, None)
        finally:
            if not claimed.is_set():
                if warmup:
                    await warmup.close()
                await pool.retire()

    def refresh_routes(self):
        """Keep the paired identity independent from the route used for each call."""
        here = self.tail
        node = self.identity.get("nodeId")
        nics = self.direct.nics if self.direct else []
        # A paired host can dial via the OS without a trusted LAN or native
        # Tailscale address. Keep its identity, never advertise a guessed IP.
        if node and (here or nics or (self.tls_enabled and self.outbound_overlay)):
            prior = self.state.get("host") or (identify(here, node) if here else ["lan_" + node, "local", node])
            # A changed Tailscale account must still fail closed, while loss of
            # Tailscale alone must not disable a paired local network.
            if not here or prior[:2] == ["lan_" + node, "local"]:
                here = Machine(prior[0], prior[1], here.ip if here else (nics[0][1] if nics else ""),
                               self.identity.get("name", "Labtender"))
        visible = dict(self.tail_peers)
        for pk, (machine, alias) in self.aliases.items():
            visible.pop(pk, None)
            visible[alias.id] = alias
        now = time.monotonic()
        for pk, (machine, until) in list(self.routes.items()):
            if (until <= now or not self.tls_enabled or not self.direct.alive
                    or (self.overlay_target(pk) != machine.ip
                        if machine.direct.source is None else
                        not self.lan_enabled or self.direct.local(machine.ip) != machine.direct.source)):
                del self.routes[pk]
            elif pk not in visible or visible[pk].owner == machine.owner:
                visible[pk] = machine
        if self.paused:
            visible.clear()
        changed = self.here != here or self.visible != visible
        if self.here != here:
            self.network_generation += 1
            self.overlay_failures.clear()
            self.backoff.clear()
            self.found.clear()
            self.studio.learned.clear()
            self.reachable.clear()
            for pk in self.links:
                self.views.disconnect(pk)
        # Keep offline printer names, never their previous "connected" status.
        for pk, before in self.visible.items():
            if before != visible.get(pk):
                self.found.pop(pk, None)
                self.studio.learned.pop(pk, None)
                self.reachable.pop(pk, None)
                self.views.disconnect(pk)
        self.here, self.visible = here, visible
        # A network probe can be late (e.g. after wake). Only a real change
        # of identity or invalid membership should erase durable replicas.
        if here and self.key and (self.workspace.invalid or self.state["host"] != identify(here, node)):
            self.snapshots.clear()
            self.quality.clear()
            self.views.forget()
            self.details.clear()
        for pk, link in self.links.items():
            if pk in visible and visible[pk].owner != link["owner"]:
                self.forget(pk)
        if changed:
            self.next_search = 0
            self.next_alias_search = 0
            if self.center and self.center.last_majority and not self.center.recovery.reachable():
                self.center.last_majority = 0
            self.wake.set()

    @property
    def paused(self):
        return bool(self.key and self.state.get("paused"))

    @property
    def overlay_only(self):
        return bool(self.direct and self.key and not self.paused and self.state.get("overlayOnly"))

    @property
    def lan_enabled(self):
        return bool(self.direct and self.key and not self.paused and self.state.get("lan") and not self.overlay_only)

    @property
    def tls_enabled(self):
        return self.lan_enabled or self.overlay_only

    @property
    def can_overlay_only(self):
        return bool(self.direct and (self.tail or self.outbound_overlay or self.surge_ip))

    def clear_direct(self):
        self.network_generation += 1
        self.overlay_failures.clear()
        self.routes.clear()
        self.backoff.clear()
        self.refresh_routes()
        self.wake.set()

    def direct_hello(self, req):
        service = self.direct
        sender = req.headers.get("x-lab-node", "")
        key = req.headers.get("x-lab-key", "")
        nonce = req.headers.get("x-lab-nonce", "")
        if (not self.tls_enabled or not self.available or not service.alive
                or (self.overlay_only and not service.overlay_client(req.scope))
                or req.scope.get(lan_mesh.TLS_MARKER) != service.pin or not service.pin
                or not NODE.fullmatch(nonce) or not NODE.fullmatch(sender) or not KEY.fullmatch(key)
                or "origin" in req.headers or req.headers.get("host") != "%s:%d" % ((self.surge_ip, lan_mesh.PORT) if service.forwarded(req.scope) else tuple(req.scope["server"]))):
            return Response(status_code=403)
        name = self.identity.get("name") or self.here.name
        accepts = any(v["node"] == sender and v["key"] == key for v in self.links.values())
        if service.overlay_client(req.scope) and not accepts:
            return self.denied(req)
        try:
            tag = proof(self.key, key, self.state["host"], [sender, key],
                        "DIRECT", name, str(accepts), "", nonce, service.pin)
        except ValueError:
            return Response(status_code=403)
        return JSONResponse(dict(host=self.state["host"], name=name, accepts=accepts, tag=tag,
                                 **self.workspace.hello(req.headers)),
                            headers={"Cache-Control": "no-store"})

    async def probe_direct(self, route, *, transport=None, dial=None):
        """Never use a route from a beacon until the peer proves the TLS pin."""
        # A slow overlay has its own limit and must not occupy LAN discovery.
        async with (contextlib.nullcontext() if dial else self.pending):
            if (not self.available or not self.tls_enabled or not self.direct.alive
                    or (self.overlay_only and route.source is not None)):
                return
            if (self.backoff.get(route.ip, 0) > time.monotonic()
                    or dial and (not dial.current() or dial.pk in self.visible)):
                return
            key, node, nonce = self.key, self.identity["nodeId"], secrets.token_hex(16)
            try:
                headers = {"x-lab-key": public(key), "x-lab-node": node, "x-lab-nonce": nonce,
                           "x-lab-members": "2" if self.workspace.log else "1"}
                hooks = {"request": [dial.preconnect] if dial and not route.pin else []}
                if transport is None:
                    hooks["request"].append(mesh_http.guard_handshake)
                    transport = httpx.AsyncHTTPTransport(local_address=route.source, verify=route.context,
                                                         trust_env=False, retries=0)
                budget = mesh_http.OVERLAY_DIAL if route.source is None else 3
                async with asyncio.timeout(budget), httpx.AsyncClient(
                        transport=transport, trust_env=False, timeout=budget, event_hooks=hooks) as client:
                    reconnect = None
                    if (dial and route.pin and not dial.link.get("snapshotDenied")
                            and self.transport is None and self.returning_overlay(dial.pk)):
                        def reconnect():
                            return (dial.current() and not self.paused and dial.pk not in self.visible
                                    and not dial.link.get("snapshotDenied"))
                    async with mesh_http.stream_get(client, route.url("/hello"), headers, reconnect) as res:
                        if dial and (not dial.current() or dial.pk in self.visible):
                            return
                        if dial and not route.pin:
                            route = dial.bound
                            if not route:
                                return
                        if res.status_code == 403:
                            await self.workspace.receive_notice(route.key, res)
                            if dial and not dial.current():
                                return
                            if route.source is None and any(
                                    link.get("group") and link["key"] == route.key and
                                    self.overlay_target(pk) == route.ip for pk, link in self.links.items()):
                                await self.introduce(client, route.url(INTRODUCE), route.key)
                            return
                        if res.status_code != 200 or res.headers.get("content-encoding"):
                            return
                        buf = bytearray()
                        async for chunk in res.aiter_bytes():
                            if len(buf) + len(chunk) > studio_members.MAX_PACKET:
                                return
                            buf.extend(chunk)
                data = json.loads(buf)
                pk, owner, other = data["host"]
                if dial and (pk != dial.pk or not dial.current()):
                    return
                name, accepts = data["name"], data["accepts"]
                if (not TOKEN.fullmatch(pk) or not TOKEN.fullmatch(owner)
                        or not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 64
                        or not isinstance(accepts, bool) or not KEY.fullmatch(data["tag"])
                        or (owner == "local" and pk != "lan_" + other)
                        or key is not self.key or not self.tls_enabled or not self.direct.alive
                        or (self.overlay_only and route.source is not None)
                        or not self.available or pk == self.here.id or other != route.node):
                    return
                expected = proof(key, route.key, data["host"], [node, public(key)],
                                 "DIRECT", name, str(accepts), "", nonce, route.pin)
                if not hmac.compare_digest(expected, data["tag"]):
                    return
                link = self.links.get(pk)
                if route.source is None and (not accepts or not link
                        or self.overlay_target(pk) != route.ip or pk in self.visible):
                    return
                if link:
                    if (link["node"], link["key"], link["owner"]) != (other, route.key, owner):
                        return
                elif (time.monotonic() > self.search_until or pk in self.tail_peers
                      and self.tail_peers[pk].owner != owner
                      or any(v["node"] == other or v["key"] == route.key for v in self.links.values())):
                    return
                if pk not in self.routes and len(self.routes) >= MAX_PEERS + lan_mesh.MAX_CANDIDATES:
                    return
                machine = Machine(pk, owner, route.ip, name, route)
                self.routes[pk] = (machine, time.monotonic() + (60 if machine.overlay else lan_mesh.TTL))
                self.refresh_routes()
                if self.visible.get(pk) == machine:
                    self.workspace.observe(data, pk, owner, other, route.key)
                    self.found[pk] = dict(machine=machine, key=route.key, node=other,
                                          accepts=accepts, at=time.monotonic())
            except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
                if dial and mesh_http.certificate_changed(exc):
                    raise ssl.SSLCertVerificationError() from exc
                return

    def url(self, peer, path):
        return peer.direct.url(path) if peer.direct else f"http://{peer.ip}:{PORT}{PREFIX}{path}"

    def tail_machine(self, pk):
        return next((m for m, alias in self.aliases.values() if alias.id == pk), self.tail_peers.get(pk))

    def forget(self, pk):
        if self.center:
            self.center.vote_paths.pop(pk, None)
        self.quality.pop(pk, None)
        self.views.forget(pk)
        self.studio.learned.pop(pk, None)
        self.capabilities.pop(pk, None)
        if self.plugins:
            self.plugins.center_peers.discard(pk)
            self.plugins.scheduler.notify()
        self.found.pop(pk, None)
        self.snapshots.pop(pk, None)
        self.details.pop(pk, None)
        self.reachable.pop(pk, None)

    def trusted(self, pk):
        link = self.links.get(pk)
        peer = self.visible.get(pk)
        hit = self.found.get(pk)
        return bool(self.available and not self.paused and link and peer and peer.owner == link["owner"]
                    and (not hit or (hit["key"] == link["key"] and hit["node"] == link["node"])))

    def congested(self, pk):
        q = self.quality.get(pk)
        return pk in self.writing or bool(q and (q["delay"] > 4 or time.monotonic()-q["seen"] > 10))

    def connected(self, pk):
        return self.trusted(pk) and time.monotonic() - self.reachable.get(pk, -100) < (30 if self.visible[pk].overlay else 12)

    def incoming_peer(self, req):
        if self.paused or not self.available:
            return None
        return self._endpoint_peer(req)

    def _endpoint_peer(self, req):
        """Match the network endpoint only. Never grants dashboard access."""
        dest, port = req.scope["server"]
        if lan_mesh.TLS_MARKER in req.scope and self.direct and self.direct.forwarded(req.scope):
            dest = self.surge_ip
        if req.headers.get("host") != f"{dest}:{port}" or "origin" in req.headers:
            return None
        pk = req.headers.get("x-lab-from")
        address = req.headers.get("x-lab-to")
        if lan_mesh.TLS_MARKER in req.scope:
            peer = self.visible.get(pk)
            if self.direct and self.direct.overlay_client(req.scope):
                link = self.links.get(pk)
                if (link and self.tls_enabled and self.direct.alive and port == lan_mesh.PORT
                        and self.direct.pin == req.scope[lan_mesh.TLS_MARKER] and address == self.here.id
                        and req.headers.get("x-lab-key") == link["key"]):
                    # An outbound-only laptop has no dialable reverse route.
                    return Machine(pk, link["owner"], req.client.host, link["name"])
                return None
            if (self.lan_enabled and self.direct.alive and self.direct.pin == req.scope[lan_mesh.TLS_MARKER]
                    and self.direct.local(req.client.host) == dest and port == lan_mesh.PORT
                    and address == self.here.id and peer):
                # Both ends may choose different outbound routes. A valid request
                # still needs the linked key, fresh nonce and body digest.
                return peer
            return None
        if not self.tail or dest != self.tail.ip or port != PORT or address != self.tail.id:
            return None
        machine = self.tail_peers.get(pk)
        if machine and req.client.host == machine.ip:
            alias = self.aliases.get(pk, (None, machine))[1]
            return self.visible.get(alias.id)
        return None

    def hello(self, req):
        if lan_mesh.TLS_MARKER in req.scope:
            return self.direct_hello(req)
        peer = self.incoming_peer(req)
        if not peer:
            return Response(status_code=403)
        return JSONResponse(dict(protocol=1, local=self.here.owner == "local", node=self.identity["nodeId"], key=public(self.key),
                                 **self.workspace.hello(req.headers),
                                 accepts=self.trusted(peer.id) and
                                 self.links[peer.id]["key"] == req.headers.get("x-lab-key")),
                            headers={"Cache-Control": "no-store"})

    @cached_property
    def ssl_context(self):
        # httpx initializes its CA store even for HTTP over the Tailscale tunnel.
        # Avoid reloading certificates on every peer poll.
        return ssl.create_default_context()

    def client(self, peer, timeout):
        transport = self.transport or httpx.AsyncHTTPTransport(
            local_address=peer.direct.source if peer.direct else self.tail.ip,
            retries=0, trust_env=False, verify=peer.direct.context if peer.direct else self.ssl_context,
        )
        return httpx.AsyncClient(transport=transport, trust_env=False, timeout=timeout,
                                 follow_redirects=False, headers={"Accept-Encoding": "identity"},
                                 event_hooks={"request": [mesh_http.guard_handshake]} if peer.direct else {})

    def probe_plan(self, target):
        """A hedge is possible only on the exact first hop's control pool."""
        pk = self.studio.gateway(target) if isinstance(target, studio.Route) else target
        entry = self.background.get(pk)
        if (entry and entry[0] is self.visible.get(pk) and entry[1] is self.links.get(pk)
                and self.connected(pk)):
            return entry[3].probe()

    def background_client(self, peer, timeout, valid, method, path, control=None, probe=None):
        # Never queue a device command, a file upload, or a live feed behind
        # housekeeping. Only the monitor owning this exact route may lend it.
        entry = self.background.get(peer.id)
        if control == mesh_http.HEDGE and (not probe or not entry or probe.pool is not entry[3]
                or entry[0] is not peer or entry[1] is not self.links.get(peer.id)
                or method != "POST" or path != studio_store.RPC):
            raise mesh_http.NoSpare
        if (entry and entry[0] is peer and entry[1] is self.links.get(peer.id)
                and (method == "GET" or path in (studio_store.RPC, studio_chat.SYNC))):
            if control and path == studio_store.RPC:
                if probe is not None:
                    return entry[3].borrow(timeout, valid, control, probe=probe)
                return entry[3].borrow(timeout, valid, control)
            return entry[2].borrow(timeout, valid)
        return self.client(peer, timeout)

    def headers(self, peer):
        sender = self.here if peer.direct else self.tail
        target = peer if peer.direct else self.tail_machine(peer.id)
        return {"x-lab-from": sender.id, "x-lab-to": target.id, "x-lab-key": public(self.key)}

    async def probe(self, peer):
        async with self.pending:
            if peer.direct or not self.available or self.visible.get(peer.id) != peer:
                return
            key = self.key
            try:
                async with asyncio.timeout(3), self.client(peer, 2) as client:
                    url = self.url(peer, "/hello")
                    async with client.stream("GET", url, headers=self.headers(peer) | {"x-lab-members": "2" if self.workspace.log else "1"}) as res:
                        if res.status_code != 200 or res.headers.get("content-encoding"):
                            return
                        buf = bytearray()
                        async for chunk in res.aiter_bytes():
                            if len(buf) + len(chunk) > studio_members.MAX_PACKET:
                                return
                            buf.extend(chunk)
                data = json.loads(buf)
                if (data["protocol"] != 1 or not NODE.fullmatch(data["node"])
                        or data["node"] == self.identity["nodeId"] or not KEY.fullmatch(data["key"])
                        or data["key"] == public(key) or self.key is not key
                        or not self.available or self.visible.get(peer.id) != peer):
                    return
                key.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(data["key"])))
                if data.get("local") is True and peer.owner != "local" and peer.id not in self.links:
                    alias = Machine("lan_" + data["node"], "local", peer.ip, peer.name)
                    old = self.links.get(alias.id)
                    if (old and old["key"] != data["key"]) or alias.id in self.tail_peers:
                        return
                    self.aliases[peer.id] = (peer, alias)
                    self.refresh_routes()
                    peer = alias
                    if self.visible.get(peer.id) != peer:
                        return
                link = self.links.get(peer.id)
                if link and (data["key"] != link["key"] or data["node"] != link["node"]):
                    self.forget(peer.id)
                self.workspace.observe(data, peer.id, peer.owner, data["node"], data["key"])
                self.found[peer.id] = dict(machine=peer, key=data["key"], node=data["node"],
                                           accepts=data["accepts"] is True, at=time.monotonic())
            except (httpx.HTTPError, TimeoutError, TypeError, ValueError, KeyError, OSError, RecursionError):
                return

    def status(self, search=True):
        if search and self.available and not self.paused:
            if self.search_until < time.monotonic():
                self.next_search = 0
                self.wake.set()
            self.search_until = time.monotonic() + 15
        rows = []
        for pk in sorted(set(self.links) | set(self.found)):
            known = self.links.get(pk)
            hit = self.found.get(pk)
            if not self.available or (hit and time.monotonic() - hit["at"] > 25):
                hit = None
            if not (known or hit):
                continue
            peer = hit["machine"] if hit else None
            info = known or hit
            visible = self.visible.get(pk)
            changed = bool(known and (
                (visible and known["owner"] != visible.owner) or
                (hit and (known["key"] != hit["key"] or known["node"] != hit["node"]))
            ))
            rows.append(dict(id=pk, name=peer.name if peer else known["name"],
                             node=info["node"], key=info["key"],
                             member=bool(known and known.get("group")),
                             approved=bool(known), requesting=bool(hit and hit["accepts"]),
                             transport=("lan" if visible.direct and visible.direct.source else "tailscale") if visible else None,
                             changed=changed, online=bool(not changed and (hit or self.connected(pk))),
                             connected=not changed and self.connected(pk)))
        return dict(enabled=bool(self.key), ready=bool(self.here and time.monotonic()-self.last < MAX_AGE),
                    workspaceInvalid=self.workspace.invalid,
                    mismatch=self.identity_mismatch,
                    lan=bool(self.direct and self.direct.nics), lanEnabled=self.lan_enabled,
                    paused=self.paused, overlayOnly=self.overlay_only, canOverlayOnly=self.can_overlay_only,
                    lanError=bool(self.direct and self.direct.failure), tailscale=bool(self.tail),
                    tailscaleProxy=self.tailscale_proxy,
                    backend=self.backend, key=public(self.key) if self.key else "",
                    name=(self.identity.get("name") if self.tls_enabled else None) or (self.here.name if self.here else ""),
                    peers=rows, **({"workspace": self.workspace.status()} if search and self.available else {}))

    def topology(self):
        """Project paired hosts and their authenticated paths. Viewing the map never starts discovery."""
        state = self.status(search=False)
        peers = []
        own = {v: k for k, v in self.shared.identities().items()} if self.shared else {}
        seen = {}

        def add(summary, rows):
            # Don't expose pairing keys, addresses or job data. A missing snapshot
            # and a confirmed empty host have different meanings in the map.
            if rows is not None and not summary["changed"] and not state["mismatch"]:
                rows = device_support.devices(rows)
                summary["devices"] = [
                    dict(id=d["id"], name=d["name"],
                         kind=d.get("kind") if d.get("kind") in ("3d", "photo") else "generic",
                         online=bool(summary["connected"] and d.get("online") is True),
                         openFrame=d.get("openFrame") is True)
                    for d in rows
                ]
                for item, source in zip(summary["devices"], rows):
                    value = source.get("physical")
                    if isinstance(value, str) and KEY.fullmatch(value):
                        if value in own:
                            item["alsoLocal"] = own[value]
                        key = (item["kind"], value)
                        if key in seen:
                            item["sameAs"] = seen[key]
                            item["duplicate"] = True
                        seen.setdefault(key, dict(node=summary["node"], id=item["id"]))
            if any(link.get("group") and link["node"] == summary["node"] for link in self.links.values()):
                summary["managedMember"] = True
            peers.append(summary)

        relayed = self.members()
        for peer in state["peers"]:
            if not peer["approved"] or peer["node"] in relayed:
                continue
            summary = {k: peer[k] for k in (
                "node", "name", "connected", "changed", "online", "requesting", "transport"
            )}
            if peer["member"] and summary["connected"]:
                summary["automatic"] = True
            if not peer["changed"] and not state["mismatch"]:
                if q := self.quality.get(peer["id"]):
                    summary["syncAge"] = int(studio.sample_age(q, time.time()))
                summary["name"] = studio.display_name(peer["name"], self.details.get(peer["id"]))
            if peer["connected"] and peer["id"] in self.capabilities:
                summary["capabilities"] = self.capabilities[peer["id"]]
            pk = peer["id"]
            rows = self.snapshots.get(pk)
            if not peer["changed"] and not state["mismatch"]:
                offline = self.views.started and not summary["connected"]
                if self.replication:
                    summary["copy"] = self.replication.receipt(pk)
                    if not offline and pk in self.details:
                        detail = self.details[pk]
                        if detail:
                            summary["detail"] = detail
                        summary["support"] = "available" if detail else (
                            "unsupported" if detail is None else "unavailable")
                if offline:
                    cached = self.views.host(pk)
                    if cached:
                        summary["lastHost"] = cached
                    summary["name"] = studio.display_name(peer["name"], cached)
                    stamp, rows = self.views.devices(pk)
                    if rows is not None:
                        summary["syncAge"] = max(0, int(time.time()-stamp))
            add(summary, rows)
        for member in relayed.values():
            path = member.route.nodes
            summary = dict(node=member.node, name=member.name, transport=member.transport,
                           via=path[-2], path=list(path), slicer=member.slicer,
                           connected=member.online, online=member.online, changed=False, requesting=True)
            if channel := self.fast(member.route):
                summary.update(automatic=True, transport=channel.kind,
                               path=[path[0], member.node], via=None)
            if member.detail:
                summary.update(detail=member.detail, support="available")
            else:
                summary["support"] = "unavailable"
            add(summary, member.rows)
        visible = {p["node"] for p in peers if not p["changed"]}
        seals = {link["node"]: studio.seal(link) for link in self.links.values()
                 if link["node"] in visible}
        seals.update({m.node: m.route.seal for m in relayed.values()})
        edges = self.studio.edges(seals) if state["ready"] and not state["mismatch"] else []
        return dict(edges=edges, ready=state["ready"], enabled=state["enabled"],
                    lan=state["lan"], lanEnabled=state["lanEnabled"], tailscale=state["tailscale"],
                    tailscaleProxy=state["tailscaleProxy"], mismatch=state["mismatch"], peers=peers)

    def original_network(self):
        restored = self.state.copy()
        trial = restored.pop("networkTrial")
        for field in ("lan", "overlayOnly", "paused"):
            restored.pop(field, None)
        return restored | trial["before"]

    def finish_trial(self, keep=False):
        if "networkTrial" not in self.state:
            return
        new = self.state.copy() if keep else self.original_network()
        new.pop("networkTrial", None)
        try:
            self.persist(self.path, new)
        except OSError:
            if keep:
                raise HTTPException(503, "未能保存，仍将自动恢复") from None
            self.trial_timer = asyncio.get_running_loop().call_later(1, self.finish_trial)
            return
        if self.trial_timer:
            self.trial_timer.cancel()
        self.trial_until = 0
        self.activate(self.key, new, "restore")

    def network_status(self, req):
        trial = self.state.get("networkTrial")
        remaining = self.trial_until - time.monotonic()
        info = dict(lanEnabled=self.lan_enabled, overlayOnly=self.overlay_only,
                    canOverlayOnly=self.can_overlay_only, paused=self.paused)
        if trial:
            info["seconds"] = max(0, int(remaining + .999))
            # Only a separate read under the new policy discloses the receipt.
            fresh = "clientPort" not in trial or trial["clientPort"] != req.client.port
            if (fresh and req.method == "GET" and remaining > 0
                    and req.scope.get("labtender.operator") == trial["owner"]):
                info["receipt"] = trial["receipt"]
        return info

    def network_edit(self, data, req):
        if not isinstance(data, dict):
            raise HTTPException(400)
        owner = req.scope.get("labtender.operator")
        trial = self.state.get("networkTrial")
        if data.get("action") == "keep":
            if (not trial or time.monotonic() >= self.trial_until or trial["owner"] != owner
                    or data.get("receipt") != trial["receipt"]):
                raise HTTPException(409, "设置已过期，请重新核对连接")
            self.finish_trial(True)
        else:
            if data not in ({"action":"lan","enabled":True}, {"action":"overlayOnly"}, {"action":"pause"}):
                raise HTTPException(400)
            before = {k:self.state[k] for k in ("lan", "paused", "overlayOnly") if k in self.state}
            token = dict(before=before, receipt=secrets.token_hex(24), owner=owner)
            if req.scope.get("labtender.remote"):
                token["clientPort"] = req.client.port
                req.scope["labtender.reconnect"] = True
            self.change(data, trial=token)
        return self.network_status(req)

    def change(self, data, *, trial=None):
        if "networkTrial" in self.state:
            raise HTTPException(409, "请先确认网络设置或等待自动恢复")
        if self.workspace.invalid:
            raise HTTPException(409, "工作室成员记录校验失败，请恢复本机备份后重启")
        if not isinstance(data, dict):
            raise HTTPException(400)
        overlay = data in ({"action": "enableOverlay"}, {"action": "overlayOnly"})
        if overlay and not self.can_overlay_only:
            raise HTTPException(409, "请先连接 Tailscale 或 Surge")
        if data in ({"action": "enable"}, {"action": "enableOverlay"}):
            if self.key or not self.here or time.monotonic()-self.last >= MAX_AGE:
                raise HTTPException(409, "请连接局域网或 Tailscale 后刷新")
            key = X25519PrivateKey.generate()
            new = dict(secret=key.private_bytes_raw().hex(), links={}, lan=not overlay,
                       host=identify(self.here, self.identity["nodeId"]))
            if overlay:
                new["overlayOnly"] = True
        elif data == {"action": "pause"} and self.key:
            key, new = self.key, self.state | {"paused": True}
        elif data == {"action": "overlayOnly"} and self.available:
            key, new = self.key, self.state | {"lan": False, "overlayOnly": True}
            new.pop("paused", None)
        elif (data.get("action") == "lan" and set(data) == {"action", "enabled"}
              and type(data["enabled"]) is bool and self.key and self.direct):
            key, new = self.key, self.state | {"lan": data["enabled"]}
            new.pop("overlayOnly", None)
            new.pop("paused", None)
        elif data.get("action") == "overlay" and self.available:
            pk = data.get("id")
            link = self.links.get(pk) if isinstance(pk, str) else None
            if not link or link["node"] != data.get("node") or link["key"] != data.get("key"):
                raise HTTPException(409, "配对已变化")
            try:
                ip = str(ipaddress.IPv4Address(str(data.get("ip"))))
                if ipaddress.IPv4Address(ip) not in NET:
                    raise ValueError
            except ValueError:
                raise HTTPException(400, "请输入对方的 Tailscale IPv4 地址")
            changed = link | {"overlay": ip}
            if ip != link.get("overlay"):
                changed.pop("overlayTLS", None)
            key, new = self.key, self.state | {"links": self.links | {pk: changed}}
        elif data == {"action": "disable"}:
            key, new = None, {}
        elif (set(data) == {"action", "id", "key", "node"} and self.key
              and isinstance(data["id"], str) and data["action"] in ("pair", "remove")):
            pk, key = data["id"], self.key
            if self.workspace.log and (data["action"] == "pair" or self.links.get(pk, {}).get("group")):
                raise HTTPException(409, "请通过工作室成员列表邀请或移出主机")
            links = self.links.copy()
            info = links.get(pk) if data["action"] == "remove" else self.found.get(pk)
            if not info or info["key"] != data["key"] or info["node"] != data["node"]:
                raise HTTPException(409, "节点信息已变化，请刷新后重试")
            if data["action"] == "remove":
                del links[pk]
            else:
                if (not self.available or time.monotonic()-info["at"] > 25 or pk in links
                        or len(links) >= MAX_PEERS or self.visible.get(pk) != info["machine"]
                        or any(v["node"] == info["node"] or v["key"] == info["key"] for v in links.values())):
                    raise HTTPException(409, "节点已变化、已连接或已达连接上限")
                links[pk] = dict(key=info["key"], node=info["node"], name=info["machine"].name,
                                 owner=info["machine"].owner, cacheEpoch=secrets.token_hex(16))
            # A removed peer must not reappear via a different neighbour.
            removed = set(self.state.get("removed", []))
            if data["action"] == "remove":
                removed.add(info["node"])
            else:
                removed.discard(info["node"])
            new = self.state | dict(links=links, removed=sorted(removed))
        else:
            raise HTTPException(400, "无效的节点操作")
        if trial:
            new["networkTrial"] = trial
        try:
            self.persist(self.path, new)
        except OSError:
            raise HTTPException(503, "未能保存节点设置") from None
        if trial:
            self.trial_until = time.monotonic() + 60
            self.trial_timer = asyncio.get_running_loop().call_later(60, self.finish_trial)
        self.activate(key, new, data["action"], data.get("id"))
        return self.status()

    def activate(self, key, new, action, pk=None):
        previous_policy = (self.overlay_only, self.paused)
        self.key, self.state = key, new
        if self.plugins:
            self.plugins.prune()
            self.plugins.center_peers.intersection_update(self.links)
            self.plugins.scheduler.notify()
        if previous_policy != (self.overlay_only, self.paused):
            # Drop broadcasts, outstanding local paths and listener pins
            # before reporting success. Reopen only on allowed interfaces.
            if self.direct:
                self.direct.stop()
            if self.paused:
                self.found.clear()
                self.reachable.clear()
                self.studio.learned.clear()
                self.reverse_hints.clear()
            self.shortcuts.clear()
            self.clear_direct()
        elif not self.tls_enabled:
            self.clear_direct()
        if not key:
            self.workspace = studio_members.Membership(self)
            if self.center:
                self.center.refresh()
            self.shortcuts.clear()
            self.contacts.clear()
            self.studio.learned.clear()
            self.studio.revoked.clear()
            self.capabilities.clear()
            self.found.clear()
            self.snapshots.clear()
            self.quality.clear()
            self.views.forget()
            self.details.clear()
            self.reachable.clear()
        elif action == "remove":
            self.forget(pk)
        self.refresh_routes()
        self.next_search = 0
        if self.direct:
            self.direct.rescan.set()
        self.wake.set()

    def sign(self, pk, method, path, query="", filename="", body=b""):
        peer, link = self.visible[pk], self.links[pk]
        stamp = f"{int(time.time())}.{secrets.token_hex(16)}"
        digest = hashlib.sha256(body).hexdigest()
        tag = proof(self.key, link["key"], self.state["host"], identify(peer, link["node"]),
                    method + link.get("group", ""), path, query, filename, stamp, digest)
        headers = self.headers(peer) | {"x-lab-stamp": stamp, "x-lab-tag": tag, "x-lab-digest": digest}
        if filename:
            headers["x-labtender-filename"] = filename
        if method == "POST":
            wrapped = studio.parse(path)
            headers["content-type"] = ("application/octet-stream" if is_upload(wrapped[1] if wrapped else path)
                                       else "application/json")
        return headers

    def inbound_valid(self, peer, req):
        if lan_mesh.TLS_MARKER in req.scope and self.direct and self.direct.overlay_client(req.scope):
            return self.incoming_peer(req) == peer and (peer.id not in self.visible or self.trusted(peer.id))
        return self.trusted(peer.id) and self.visible.get(peer.id) == peer

    def verify(self, peer, req, path):
        wrapped = studio.parse(path)
        if (not peer or not self.inbound_valid(peer, req)
                or not ((device_operation(req.method, wrapped[1]) or member_rpc(req.method, wrapped[1]) or (req.method == "GET" and wrapped[1] in REPLICA_GET)) if wrapped else permitted(req.method, path))):
            return False
        link = self.links[peer.id]
        return self._verify_tag(req, path, link, identify(peer, link["node"]))

    def _verify_tag(self, req, path, link, sender):
        if req.headers.get("x-lab-key") != link["key"]:
            return False
        stamp = req.headers.get("x-lab-stamp", "")
        digest = req.headers.get("x-lab-digest", "")
        tag = req.headers.get("x-lab-tag", "")
        now = time.time()
        if (not re.fullmatch(r"[0-9]{10}\.[0-9a-f]{32}", stamp)
                or abs(now - int(stamp.split(".")[0])) > 90
                or not KEY.fullmatch(digest) or not KEY.fullmatch(tag)):
            return False
        expected = proof(self.key, link["key"], sender, self.state["host"],
                         req.method + link.get("group", ""), path, req.scope["query_string"].decode("latin1"),
                         req.headers.get("x-labtender-filename", ""), stamp, digest)
        if not hmac.compare_digest(tag, expected):
            return False
        for expired in [k for k, t in self.seen.items() if t < now]:
            del self.seen[expired]
        if tag in self.seen or len(self.seen) >= 8192:
            return False
        self.seen[tag] = now + 181
        return True

    def _waiting_for_discovery(self, req, sender):
        # A delayed network scan makes every route temporarily unusable.
        # A verified poll must not be confused with revoking the pairing.
        # Do not dispatch it, refresh reachability or create a return route.
        if (self.paused or not self.here or self.workspace.invalid
                or req.scope["query_string"] != studio.QUERY.encode()
                or req.headers.get("x-lab-digest") != hashlib.sha256(b"").hexdigest()):
            return False
        if time.monotonic() - self.last >= MAX_AGE:
            peer = self._endpoint_peer(req)
            if peer:
                if not self.can_snapshot(peer.id):
                    return False
                link = self.links[peer.id]
                return self._verify_tag(req, OVERVIEW, link, identify(peer, link["node"]))
        # On restart the TLS listener can precede reciprocal LAN discovery.
        link = self.links.get(sender)
        if (not link or sender in self.visible or not self.lan_enabled
                or not self.can_snapshot(sender) or not self.direct
                or not self.direct.alive or not self.direct.pin
                or req.scope.get(lan_mesh.TLS_MARKER) != self.direct.pin
                or self.direct.overlay_client(req.scope) or "origin" in req.headers
                or req.headers.get("x-lab-to") != self.here.id):
            return False
        dest, port = req.scope["server"]
        if (port != lan_mesh.PORT or req.headers.get("host") != f"{dest}:{port}"
                or self.direct.local(req.client.host) != dest):
            return False
        return self._verify_tag(req, OVERVIEW, link, [sender, link["owner"], link["node"]])

    async def introduce(self, client, url, key):
        # This message carries only a recipient-encrypted signed ledger.
        # The response never authorizes a call. Wait for a fresh signed poll.
        packet = self.workspace.introduction(key)
        if packet:
            async with client.stream("POST", url, content=packet,
                                     headers={"x-lab-key": public(self.key),
                                              "content-type": "application/octet-stream"}):
                pass

    async def introduction(self, req):
        # No dashboard handler, arbitrary URL, file, pairing or device action
        # can be reached through the proof exchange.
        key = req.headers.get("x-lab-key", "")
        if (self.paused or not self.workspace.log or not self.available or req.method != "POST"
                or not KEY.fullmatch(key) or "origin" in req.headers or req.scope["query_string"]
                or req.headers.get("content-type") != "application/octet-stream"
                or len(self.workspace.inflight) >= 3 or key in self.workspace.inflight):
            return Response(status_code=403)
        dest, port = req.scope["server"]
        if lan_mesh.TLS_MARKER in req.scope:
            if (not self.tls_enabled or not self.direct.alive or port != lan_mesh.PORT
                    or (self.overlay_only and not self.direct.overlay_client(req.scope))
                    or req.scope[lan_mesh.TLS_MARKER] != self.direct.pin):
                return Response(status_code=403)
            if self.direct.forwarded(req.scope):
                dest = self.surge_ip
        elif (not self.tail or port != PORT or dest != self.tail.ip
              or not any(v.ip == req.client.host for v in self.tail_peers.values())):
            return Response(status_code=403)
        if req.headers.get("host") != f"{dest}:{port}":
            return Response(status_code=403)
        group = self.workspace
        group.inflight.add(key)
        try:
            buf = bytearray()
            async with asyncio.timeout(8):
                async for chunk in req.stream():
                    if len(buf) + len(chunk) > studio_members.MAX_PACKET:
                        return Response(status_code=413)
                    buf.extend(chunk)
            if group is self.workspace and group.learn(bytes(buf), key):
                return Response(status_code=204)
        except TimeoutError:
            pass
        finally:
            group.inflight.discard(key)
        return Response(status_code=403)

    def denied(self, req):
        if (req.method == "GET" and "origin" not in req.headers and
                (notice := self.workspace.notice(req.headers.get("x-lab-key")))):
            return Response(notice, status_code=403, media_type=studio_members.NOTICE,
                            headers={"Cache-Control": "no-store"})
        return Response(status_code=403)

    async def incoming(self, scope, receive, send, dashboard, admin):
        req = Request(scope, receive)
        path = scope["path"][len(PREFIX):]
        if path == INTRODUCE:
            try:
                response = await self.introduction(req)
            except ClientDisconnect:
                return
            return await response(scope, receive, send)
        if req.method == "GET" and path == "/hello":
            return await self.hello(req)(scope, receive, send)
        sender = req.headers.get("x-lab-from", "")
        if re.fullmatch(r"fast_[a-f0-9]{32}", sender) and not isinstance(self, Shortcut):
            channel = self.shortcuts.get(sender[5:])
            if (not channel or not channel.authorized() or not
                    (device_operation(req.method, path) or
                     (req.method == "GET" and path == OVERVIEW and scope["query_string"] == studio.QUERY.encode()))):
                return await Response(status_code=403)(scope, receive, send)
            return await channel.incoming(dict(scope, **{"labtender.shortcut": True}), receive, send, dashboard, admin)
        peer = self.incoming_peer(req)
        if not self.verify(peer, req, path):
            if (peer is None and path == OVERVIEW and req.method == "GET"
                    and not isinstance(self, Shortcut) and self._waiting_for_discovery(req, sender)):
                return await Response(status_code=503, headers={"Cache-Control": "no-store"})(scope, receive, send)
            response = self.denied(req) if path == OVERVIEW else Response(status_code=403)
            return await response(scope, receive, send)
        link = self.links[peer.id]
        envelope = studio.parse(path)
        route, operation = envelope or (None, path)
        final = route is None or route.nodes[-1] == self.identity["nodeId"]
        work = route and member_rpc(req.method, operation)
        if route and (work or operation in (REPORT, "/api/v1/files")):
            if (not self.workspace.log or link.get("group") != self.workspace.log.group
                    or not set(route.nodes).issubset(c["node"] for c in self.workspace.log.active.values())):
                return await Response(status_code=403)(scope, receive, send)
        if work:
            # The relay authenticates each hop. Bind the original caller to
            # the operation separately, so jobs survive a change of gateway.
            origin = self.compute_member(route.nodes[0])
            if not origin or self.links[origin].get("group") != link.get("group"):
                return await Response(status_code=403)(scope, receive, send)
            origin_link = self.links[origin]
            if final:
                stamp = req.headers.get("x-lab-work-stamp", "")
                tag = req.headers.get("x-lab-work-tag", "")
                if (not re.fullmatch(r"[0-9]{10}\.[a-f0-9]{32}", stamp)
                        or abs(time.time() - int(stamp[:10])) > 90 or not KEY.fullmatch(tag)
                        or tag in self.seen or len(self.seen) >= 8192
                        or not hmac.compare_digest(tag, proof(
                            self.key, origin_link["key"], route.nodes[0], route.nodes[-1],
                            "WORK:" + req.method + link["group"], path,
                            req.scope["query_string"].decode("latin1"), "", stamp, req.headers["x-lab-digest"]))):
                    return await Response(status_code=403)(scope, receive, send)
                self.seen[tag] = time.time() + 181
        target = HOST_ROUTE.fullmatch(operation)
        if target:
            # A legacy pairing or shortcut never confers workspace administration.
            if (not link.get("group") or not self.workspace.log or link["group"] != self.workspace.log.group
                    or target[1] != (route.nodes[-1] if route else self.identity["nodeId"])):
                return await Response(status_code=403)(scope, receive, send)

        def valid():
            if not (self.inbound_valid(peer, req) and self.links.get(peer.id) is link):
                return False
            if not route:
                return True
            if work and (self.links.get(origin) is not origin_link or not self.can_snapshot(origin)):
                return False
            return (self.studio.accepts(route, peer.id, work_origin=origin_link if work else None)
                    and (not final or route.seal == studio.seal({"key": public(self.key)})))

        def interrupted():
            # We already authenticated this exact request. Discovery may
            # expire or a route may change while awaiting the ASGI body.
            # A new identity or a revoked/disabled pair still fails closed.
            if (path == OVERVIEW and req.method == "GET" and not isinstance(self, Shortcut)
                    and scope["query_string"] == studio.QUERY.encode()
                    and not self.paused and not self.workspace.invalid
                    and self.links.get(peer.id) is link and self.can_snapshot(peer.id)
                    and (time.monotonic() - self.last >= MAX_AGE or self.visible.get(peer.id) != peer)):
                return Response(status_code=503, headers={"Cache-Control": "no-store"})
            return Response(status_code=403)

        if not valid():
            return await interrupted()(scope, receive, send)
        try:
            # GET has an empty signed payload, but ASGI still delivers a request.
            # Drain it before replay so stream listeners see only real disconnects.
            if req.method == "GET":
                async for chunk in req.stream():
                    if chunk:
                        raise HTTPException(413)
            raw = await payload(req, operation)
        except ClientDisconnect:
            # A cancelled sibling probe or a network switch can stop the
            # stream mid-body. The signed tag stays spent, nothing reaches
            # the next hop, and the departed client needs no response.
            return
        except HTTPException as exc:
            return await Response(status_code=exc.status_code)(scope, receive, send)
        if hashlib.sha256(raw).hexdigest() != req.headers["x-lab-digest"]:
            return await Response(status_code=403)(scope, receive, send)
        if not valid():
            return await interrupted()(scope, receive, send)

        # Reconstruct only the allowlisted request. Never relay browser credentials,
        # proxy headers, arbitrary hosts, admin configuration or other links.
        headers = [(k, v) for k, v in scope["headers"] if k in
                   (b"host", b"content-type", b"accept", b"x-labtender-filename", b"x-lab-delta", b"x-lab-relay", b"x-lab-passive", b"x-lab-slow", b"x-lab-base")]
        headers.append((b"content-length", str(len(raw)).encode()))
        inner = dict(scope, path=operation, raw_path=operation.encode(), headers=headers)
        if lan_mesh.TLS_MARKER in scope and self.direct and self.direct.overlay_client(scope):
            inner[OVERLAY] = True
            # Only a verified overview on the native tailnet supplies a hint.
            # Require a fresh pinned TLS challenge before dialing application traffic.
            if (self.tail and path == OVERVIEW and req.method == "GET"
                    and any(m.ip == req.client.host for m in self.tail_peers.values())):
                previous = self.overlay_target(peer.id)
                self.reverse_hints[peer.id] = (link, time.monotonic() + 90, req.client.host)
                if self.overlay_target(peer.id) != previous:
                    self.refresh_routes()
                    self.wake.set()
        inner[TUNNEL] = valid
        inner[CALLER] = origin if work else peer.id
        if target:
            inner["labtender.operator"] = route.nodes[0] if route else link["node"]
        unread = True

        async def replay():
            nonlocal unread
            if unread:
                unread = False
                return {"type": "http.request", "body": raw, "more_body": False}
            return await receive()

        async def reply(message):
            if message["type"] == "http.response.start" and valid():
                # Confirm possession of the paired installation key, including after
                # a reinstall on the same Tailscale device. Do not reuse a request tag.
                tag = proof(self.key, link["key"], self.state["host"], identify(peer, link["node"]),
                            "REPLY", path, "", "", req.headers["x-lab-stamp"], req.headers["x-lab-tag"])
                message = dict(message, headers=[*message.get("headers", []),
                                                (b"x-lab-reply", tag.encode())])
                if (final and not route and inner.get(OVERLAY) and path == OVERVIEW and req.method == "GET"
                        and scope["query_string"] == studio.QUERY.encode() and message["status"] == 200
                        and req.headers.get("x-lab-position") == "1" and req.headers.get("accept") == FEED
                        and self.center and link.get("group")):
                    # Only the paired, authenticated endpoint can issue this
                    # optional sealed response. It is never forwarded.
                    if sealed := self.center.overview_reply(peer.id, req.headers["x-lab-stamp"]):
                        message["headers"].append((b"x-lab-position", sealed.encode("ascii")))
            await send(message)

        if not final:
            # Re-sign only a known device operation for the exact next hop.
            # Never pass a peer's authentication headers to a different peer.
            try:
                response = await self.send_device(route, operation, req, raw, valid)
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            return await response(scope, receive, reply)
        if operation.startswith(AGENT):
            operation = operation[len(AGENT):]
            inner.update(path=operation, raw_path=operation.encode())
            inner["labtender.mcp"] = True
        app = dashboard if operation.startswith("/api/v1/") else admin
        await app(inner, replay, reply)

    def verified_reply(self, pk, headers, path, response):
        if not self.trusted(pk):
            return False
        peer, link = self.visible[pk], self.links[pk]
        tag = proof(self.key, link["key"], identify(peer, link["node"]), self.state["host"],
                    "REPLY", path, "", "", headers["x-lab-stamp"], headers["x-lab-tag"])
        return hmac.compare_digest(tag.encode(), response.headers.get("x-lab-reply", "").encode())

    def hop(self, route, path):
        pk = self.studio.gateway(route, management=bool(HOST_ROUTE.fullmatch(path)),
                                 alongside=route.nodes[-1] if path == studio_store.RPC else None)
        if not pk:
            raise HTTPException(503, "工作室连接已变化，请刷新后重试")
        # An older paired leaf can receive the original one-hop device request.
        # It cannot act as an intermediate or provide further routes.
        legacy = self.links[pk]["node"] == route.nodes[-1] and pk not in self.studio.learned
        return pk, path if legacy else route.encode(path)

    def compute_member(self, node):
        return next((k for k, v in self.links.items() if v["node"] == node and v.get("group")
                     and self.workspace.log and self.workspace.log.group == v["group"]
                     and self.can_snapshot(k)), None)

    def replica_target(self, pk):
        if self.connected(pk):
            return pk
        link = self.links.get(pk)
        if link and link.get("group") and self.can_snapshot(pk):
            member = self.studio.indirect().get(link["node"])
            if member and member.online and member.route.seal == studio.seal(link):
                return member.route

    def overlay_read(self, pk):
        """A background read may traverse an overlay even for an indirect peer."""
        if not self.background or not pk:
            return False
        route = self.replica_target(pk)
        first = self.studio.gateway(route) if isinstance(route, studio.Route) else route
        return first in self.background

    def rpc_relay(self, pk):
        """A slow but still live primary need not withdraw its dashboard.

        Only an encrypted workspace RPC may take this parallel path. The
        destination, signed member list and each hop must match on both ends.
        """
        link = self.links.get(pk)
        if not (link and self.connected(pk) and self.can_snapshot(pk) and link.get("group")
                and self.workspace.log and self.workspace.log.group == link["group"]):
            return
        node = link["node"]
        member = self.studio.indirect(alongside=node).get(node)
        if member and member.online and member.route.seal == studio.seal(link):
            return member.route

    def withdraw_direct(self, pk, peer):
        self.backoff[peer.ip] = time.monotonic() + 10
        self.routes.pop(pk, None)
        self.refresh_routes()
        return self.trusted(pk) and not self.visible[pk].direct

    async def read_failover(self, pk, link, peer, here, seen, exc, *, management=False):
        """Try the paired host's native tunnel before a verified member path.

        Called before returning any bytes, never for writes, HTTP errors or
        failed authentication. A newer status wins over an old socket error.
        """
        if (not transport_loss(exc)
                or self.links.get(pk) is not link or self.visible.get(pk) != peer or self.here != here
                or not self.trusted(pk) or not self.can_snapshot(pk)
                or self.reachable.get(pk) not in (None, seen)):
            return
        if peer.direct and self.direct is not None and self.tail_machine(pk):
            if not self.withdraw_direct(pk, peer):
                return
            native = self.visible[pk]
            # A newly selected address is not sufficient authority. Confirm
            # this exact installation before resuming the original GET.
            if (await self.pull(pk, preflight=True) and self.links.get(pk) is link
                    and self.visible.get(pk) == native and self.connected(pk)):
                return pk
            return
        if not link.get("group") or not self.workspace.log or link["group"] != self.workspace.log.group:
            return
        # Resolve synchronously using the same path checks as the next request.
        # No other coroutine can observe this tentative withdrawal.
        last = self.reachable.pop(pk, None)
        route = None
        try:
            relay = self.studio.indirect(management=management).get(link["node"])
            if relay and relay.online and relay.route.seal == studio.seal(link):
                route = relay.route
        finally:
            if not route and last is not None:
                self.reachable[pk] = last
        if route and last is not None:
            self.views.disconnect(pk)
            self.wake.set()
        return route

    async def file_request(self, pk, path, limit, *, body=None, filename="", query="",
                           compact=False, previous=None, continuation=None, control=None, repair=False, probe=None):
        """Bounded signed reads, file staging and peer leases. No printer commands or redirects."""
        method = "GET" if body is None else "POST"
        work = member_rpc(method, path)
        # A live library entry may have arrived over a signed member route.
        # Use the same owner for its content, never a peer's merged library.
        asset = method == "GET" and (TASK_ASSET.fullmatch(path) or
                                     STAGED_PREVIEW.fullmatch(path) or FILE_DOWNLOAD.fullmatch(path))
        read = asset or (compact and method == "GET" and path in REPLICA_GET)
        if (work or read) and isinstance(pk, str):
            pk = self.replica_target(pk) or pk
        route = pk if isinstance(pk, studio.Route) else None
        wire = path
        if (route and path in (START_LOCK, UPLOAD) and body is not None
                and (channel := self.fast(route)) and await channel.check()):
            return await channel.file_request(channel.pk, path, limit, body=body, filename=filename, query=query)
        if route:
            if work or read:
                worker = self.compute_member(route.nodes[-1])
                if not worker or (self.replica_target(worker) != route and
                                  (path != studio_store.RPC or self.rpc_relay(worker) != route)):
                    raise HTTPException(503, "工作室连接已变化")
                worker_link = self.links[worker]
            if not (work or read or (method == "POST" and path in (START_LOCK, UPLOAD))):
                raise HTTPException(403)
            pk, wire = self.hop(route, path)
        continuing = (continuation is not None and not route and path == studio_store.RPC and method == "POST"
                      and self.center and self.center.vote_paths.get(pk) is continuation
                      and self.trusted(pk) and self.can_snapshot(pk))
        if (not (self.connected(pk) or continuing) or not permitted(method, path)
                or (body is not None and not 0 < len(body) <= (LIMIT if is_upload(path) else
                    {studio_store.RPC: studio_store.LIMIT, studio_chat.SYNC: studio_chat.LIMIT, LOCAL_STAGE: 1024, START_LOCK: 512, DATASET: 16384, compute.MEASURE: 128}.get(path, 64 if compute.CANCEL.fullmatch(path) else 0)))):
            raise HTTPException(503, "对方节点未连接")
        link, peer, here = self.links[pk], self.visible[pk], self.here
        seen = self.reachable.get(pk)

        def valid():
            return (self.trusted(pk) and self.links.get(pk) is link
                    and self.visible.get(pk) == peer and self.here == here
                    and (not route or self.studio.gateway(route, alongside=route.nodes[-1]
                         if path == studio_store.RPC else None) == pk)
                    and (not route or not (work or read) or (self.links.get(worker) is worker_link
                                                            and self.can_snapshot(worker))))

        if body is not None and path not in (studio_store.RPC, studio_chat.SYNC) and (not await self.pull(pk, preflight=True) or not valid()):
            raise HTTPException(503, "无法核对目标节点，未发送文件")
        if route:
            # Re-evaluate old-leaf compatibility after the write preflight.
            _, wire = self.hop(route, path)
        url = httpx.URL(self.url(peer, wire), query=query.encode() or None)
        headers = self.sign(pk, method, wire, url.query.decode(), filename, body or b"")
        if route and work:
            headers["x-lab-work-stamp"] = headers["x-lab-stamp"]
            headers["x-lab-work-tag"] = proof(
                self.key, worker_link["key"], route.nodes[0], route.nodes[-1],
                "WORK:" + method + worker_link["group"], wire, url.query.decode(), "",
                headers["x-lab-stamp"], headers["x-lab-digest"])
        if compact and method == "GET":
            headers["accept"] = view_cache.PACKED
            if previous:
                headers["x-lab-base"] = hashlib.sha256(previous).hexdigest()
        # Reserve time for a second route inside the 22 s directory budget.
        # Large downloads and write operations retain their own deadlines.
        directory = compact and method == "GET" and path in REPLICA_GET
        timeout = 8 if directory or path in (studio_chat.SYNC, "/api/v1/files", DATASET, "/manage/studio-directories") else 65
        if peer.overlay:
            timeout = max(timeout, 20)
        try:
            def may_send():
                return valid() and (self.connected(pk) or (
                    continuing and self.center.vote_paths.get(pk) is continuation and self.can_snapshot(pk)))

            dial = mesh_http.PROBE_DEADLINE if peer.overlay and control else peer.connect_timeout
            if peer.overlay and repair and path == studio_store.RPC:
                dial = mesh_http.OVERLAY_DIAL
            session = self.background_client(peer, httpx.Timeout(timeout, connect=dial),
                                             may_send, method, path, control, probe)
            async with asyncio.timeout(timeout), session as client:
                async with client.stream(method, url, headers=headers, content=body) as res:
                    if not valid() or not self.verified_reply(pk, headers, wire, res):
                        raise HTTPException(502, "无法核实文件来源")
                    if compact and method == "GET" and res.status_code in (401, 403):
                        # Only a verified peer reply can revoke a cached view.
                        raise HTTPException(403, "来源主机已拒绝读取")
                    if res.status_code != 200 and (body is None or res.status_code not in (400, 409, 413)):
                        raise HTTPException(404 if res.status_code == 404 else 502, "来源文件不可用")
                    expected = "gzip" if path.endswith("/paths") else "identity"
                    if res.headers.get("content-encoding", "identity") != expected:
                        raise HTTPException(502, "文件编码不正确")
                    buf = bytearray()
                    async for chunk in res.aiter_raw():
                        if not valid() or len(buf) + len(chunk) > limit:
                            raise HTTPException(502, "来源文件过大或连接已变化")
                        buf.extend(chunk)
                    if not valid() or not buf:
                        raise HTTPException(502, "未收到完整的文件")
                    if res.status_code != 200:
                        try:
                            detail = json.loads(buf)["detail"]
                        except (ValueError, KeyError, TypeError, RecursionError):
                            detail = None
                        raise HTTPException(res.status_code, detail if isinstance(detail, str) else "目标节点无法读取文件")
                    if compact and method == "GET":
                        mime = res.headers.get("content-type", "").split(";")[0]
                        return await asyncio.to_thread(view_cache.unpack, mime, bytes(buf), previous, limit)
                    return bytes(buf)
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            if method == "GET" and path.startswith("/manage/replica/") and transport_loss(exc):
                raise ReplicaInterrupted(502, "备份连接已中断") from None
            if path == studio_store.RPC and transport_loss(exc):
                raise RpcInterrupted(502, "工作室连接中断") from None
            if (not route and read
                    and (alternate := await self.read_failover(pk, link, peer, here, seen, exc))):
                return await self.file_request(alternate, path, limit, query=query,
                                               compact=compact, previous=previous)
            raise HTTPException(502, "文件传输中断，请检查节点连接") from None

    async def template_catalog(self, node, key, parse):
        """Only accept an explicitly published library from this paired identity."""
        pk = next((k for k, v in self.links.items() if v["node"] == node and v["key"] == key), None)
        if not pk or not self.connected(pk):
            raise OSError("Paired host unavailable")
        link, peer, here = self.links[pk], self.visible[pk], self.here
        headers = self.sign(pk, "GET", TEMPLATES)
        url = self.url(peer, TEMPLATES)
        async with self.client(peer, 5) as client:
            async with client.stream("GET", url, headers=headers) as response:
                if not self.verified_reply(pk, headers, TEMPLATES, response):
                    raise OSError("Unverified library")
                data = await parse(response)
        if (
            not self.trusted(pk)
            or self.links.get(pk) is not link
            or self.visible.get(pk) != peer
            or self.here != here
        ):
            raise OSError("Pairing changed")
        return data

    def advertisement(self, scope):
        if (CALLER in scope and scope.get("query_string") == studio.QUERY.encode()
                and scope.get(TUNNEL, lambda: False)()):
            result = {"studio": self.studio.advertise(scope[CALLER])}
            result.update(self.workspace.advertisement(scope[CALLER]))
            if chat := self.chat.status(scope[CALLER]):
                result["chat"] = chat
            if self.tls_enabled and self.direct.alive and self.direct.der:
                result["contact"] = dict(key=public(self.key),
                    cert=base64.b64encode(self.direct.der).decode("ascii"),
                    ip=self.tail.ip if self.tail else self.surge_ip if self.tailscale_proxy else "")
            if self.tail and self.tls_enabled:
                result["overlayIP"] = self.tail.ip
            if self.plugins:
                result["computeCenter"] = 1
            if self.files:
                result["directorySync"] = 1
            if self.branding:
                result["brandVersion"] = self.branding.version()
            if self.prices:
                result["priceVersion"] = self.prices.legacy_version
                result["purchasePriceVersion"] = self.prices.version
            if self.weights:
                result["weightVersion"] = self.weights.version
            return result
        return {}

    async def sync_metadata(self, pk, link, payload):
        if self.links.get(pk) is not link or not self.connected(pk):
            return
        # A laptop behind an outbound-only route may be the sole holder
        # of a new revocation. Do not require the other host to dial back.
        if (link.get("group") and self.workspace.log
                and payload.get("membershipVersion") != self.workspace.log.version
                and self.workspace.next_introduction.get(link["key"], 0) <= time.monotonic()):
            peer = self.visible[pk]
            with contextlib.suppress(httpx.HTTPError, OSError, TimeoutError):
                async with asyncio.timeout(8), self.client(peer, 6) as client:
                    await self.introduce(client, self.url(peer, INTRODUCE), link["key"])
            if self.links.get(pk) is not link or not self.connected(pk):
                return
        if self.files and payload.get("directorySync") == 1:
            await self.files.pull_folders(pk)
        if self.branding:
            await self.branding.receive(self, pk, payload.get("brandVersion"))
        if self.prices:
            if "purchasePriceVersion" in payload:
                await self.prices.receive(self, pk, payload["purchasePriceVersion"], purchase=True)
            else:
                await self.prices.receive(self, pk, payload.get("priceVersion"))
        if self.weights:
            await self.weights.receive(self, pk, payload.get("weightVersion"))

    def receive_directory(self, pk, directory):
        before = self.studio.learned.get(pk, {})
        self.studio.receive(pk, directory)
        after = self.studio.learned.get(pk, {})
        changed = before.keys() != after.keys()
        for node, item in after.items():
            previous = before.get(node)
            if (item.online and (not previous or not previous.online or previous.route != item.route)
                    and self.center and self.center.channel):
                # A first hop may have been live long before this voter
                # appeared. The directory itself never counts as a reply.
                self.center.recovery.notify()
                self.center.wake.set()
            if previous and (previous.route != item.route or previous.online != item.online or
                             (item.rows or previous.rows) and
                             (item.sample or {}).get("stamp") != (previous.sample or {}).get("stamp")):
                changed = True
            if item.rows and item.sample and item.online:
                q = item.sample
                self.feed.timing.mark("relay", self.links[pk]["node"], source=item.node,
                                      stamp=q["stamp"], clock=q.get("clock"),
                                      age=studio.sample_age(q, time.time()), hops=len(item.route.nodes)-1)
        return changed

    async def accept_status(self, pk, peer, here, link, buf, schedule, *, preflight=False, stream=False):
        payload = json.loads(buf)
        if "relayOnly" in payload:
            # A pushed directory is only valid within the verified stream's
            # current local frame. No heartbeat, preflight, membership or jobs.
            last = self.quality.get(pk)
            clock = payload.get("sampleClock")
            prior = (last or {}).get("clock")
            if not (stream and not preflight and payload["relayOnly"] is True
                    and self.links.get(pk) is link and self.here == here and self.visible.get(pk) == peer
                    and self.connected(pk) and prior and isinstance(clock, dict)
                    and not last.get("interrupted") and studio.sample_age(last, time.time()) < mesh_feed.FRESH
                    and last["stamp"] == payload.get("timestamp")
                    and type(clock.get("number")) is int
                    and clock.get("session") == prior["session"] and clock["number"] == prior["number"]):
                return
            self.receive_directory(pk, payload.get("studio"))
            self.passive.incoming(pk, payload.get("passive"))
            self.feed.notify()
            return True
        received = payload["devices"]
        if not isinstance(received, list) or len(received) > 256:
            return
        # Signed wire deltas use the sender's original order and IDs. Remove
        # retired devices only from the decoded, locally projected snapshot.
        rows = device_support.devices(received)
        details = None
        if "host" in payload:
            try:
                details = peer_details.project(payload["host"], link["node"], received)
            except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
                # Keep receiving device rows even if this host's optional
                # resource data is corrupt or newer than our protocol.
                details = False
        ids = set()
        for row in rows:
            if (not isinstance(row, dict) or row.get("nodeId") != link["node"]
                    or not TOKEN.fullmatch(row["id"]) or row["id"] in ids
                    or not isinstance(row["name"], str) or not isinstance(row["errors"], list)
                    or not isinstance(row["panels"], list)):
                return
            ids.add(row["id"])
        if (self.trusted(pk) and self.links.get(pk) is link and self.here == here
                and self.visible.get(pk) == peer):
            now = time.monotonic()
            interrupted = self.quality.get(pk, {}).get("interrupted")
            notify = bool(rows or self.snapshots.get(pk) or not self.connected(pk) or interrupted)
            clock = None
            if "timestamp" in payload:
                stamp = payload["timestamp"]
                received_at = time.time()
                if type(stamp) not in (float, int) or not abs(received_at-stamp) < 90:
                    return
                last = self.quality.get(pk)
                clock = payload.get("sampleClock")
                if clock is not None and not (
                        isinstance(clock, dict) and isinstance(clock.get("session"), str)
                        and re.fullmatch("[a-f0-9]{16}", clock["session"])
                        and type(clock.get("number")) is int and 0 < clock["number"] < 2**63
                        and type(clock.get("age")) in (float, int) and 0 <= clock["age"] < 12):
                    return
                # Only an advancing sample from the same process can prove a
                # clock rollback. Legacy peers still use strictly ordered stamps.
                prior = (last or {}).get("clock")
                ordered = prior and clock and prior["session"] == clock["session"]
                if last and (clock["number"] < prior["number"] if ordered else stamp < last["stamp"]):
                    return
                if last and (clock["number"] == prior["number"] if ordered else stamp == last["stamp"]):
                    # Membership can change between two polls of one sample.
                    # A repeat must never renew the telemetry deadline.
                    if not self.connected(pk) or stamp != last["stamp"]:
                        return
                    self.workspace.receive(pk, link, payload)
                    return (self.links.get(pk) is link and self.connected(pk)
                            and studio.sample_age(last, time.time()) < 12
                            and not (preflight and last.get("interrupted")))
                delay = max(0, received_at-stamp)
                initial = delay + (clock["age"] if clock else 0)
                if initial > (25 if peer.overlay and not preflight else 12):
                    return
                self.quality[pk] = dict(stamp=stamp, received=received_at, seen=now, delay=round(delay, 1),
                    initialAge=initial, clock=clock,
                    gaps=(last["gaps"] + int(now-last["seen"] > 12)) if last else 0)
                self.feed.timing.mark("receive", link["node"], stamp=stamp, clock=clock, age=initial)
            else:
                self.quality.pop(pk, None)
            if not self.connected(pk):
                self.views.disconnect(pk)
                if self.center and self.center.channel:
                    # A verified peer became usable, so a majority may be
                    # available again. No permission is inferred from the poll.
                    self.center.reconnected()
            elif interrupted and self.center and self.center.channel:
                # A signed status stream has resumed inside the connection
                # grace period. Wake a new round; the stream supplies no vote.
                self.center.recovery.notify()
                # A successful recovery already wakes the full survey.
                # Avoid racing three offers against the first two probes.
                if not self.center.recovery.urgent(pk):
                    self.center.wake.set()
            self.reachable[pk] = now
            if peer.direct and peer.direct.source is None and pk in self.routes:
                self.routes[pk] = (peer, time.monotonic() + 60)
            self.snapshots[pk] = rows
            self.details[pk] = details
            self.workspace.receive(pk, link, payload)
            if self.links.get(pk) is not link:
                return
            self.contacts[pk] = studio.contact(payload.get("contact"), studio.seal(link))
            if self.contacts[pk] and payload.get("candidate"):
                try:
                    card = studio_members.check_card(payload["candidate"])
                    if card["key"] == link["key"] and card["node"] == link["node"]:
                        self.contacts[pk]["candidate"] = card
                except studio_members.INVALID:
                    pass
            self.remember_overlay(pk, peer.ip if peer.overlay and link.get("group") else payload.get("overlayIP"))
            if link.pop("snapshotDenied", None):
                # A valid response to a new signed request is the only way
                # back. On a failed save a restart will still fail closed.
                try:
                    self.persist(self.path, self.state)
                except OSError:
                    logging.warning("Could not save restored snapshot access")
            self.studio.revoked.discard(link["node"])
            stamp = min(time.time(), self.quality.get(pk, {}).get("stamp", time.time()))
            self.views.observe(pk, rows, stamp, details)
            if "studio" in payload:
                notify = self.receive_directory(pk, payload["studio"]) or notify
                if stream and not preflight and clock and initial < mesh_feed.FRESH:
                    notify = self.passive.incoming(pk, payload.get("passive")) or notify
                # Only the selected, authenticated member path may refresh its
                # own display cache. Never turn a relay into a direct snapshot.
                if self.views.started and link.get("group") and self.studio.learned.get(pk):
                    routes = self.studio.indirect()
                    for owner, entry in self.links.items():
                        item = routes.get(entry["node"])
                        if item and item.online and item.route.nodes[1] == link["node"]:
                            self.views.observe(owner, item.rows, stamp, item.detail)
            else:
                notify = bool(self.studio.learned.pop(pk, None)) or notify
            if notify:
                self.feed.notify()
            previous = self.capabilities.get(pk, [])
            if "capabilities" in payload:
                self.capabilities[pk] = host_plugins.public_capabilities(payload["capabilities"])
            else:
                self.capabilities.pop(pk, None)
            if self.plugins:
                if payload.get("computeCenter") == 1:
                    self.plugins.center_peers.add(pk)
                else:
                    self.plugins.center_peers.discard(pk)
                def availability(rows):
                    return [(row["id"], row["busy"]) for row in rows]
                if availability(previous) != availability(self.capabilities.get(pk, [])):
                    self.plugins.scheduler.notify()
            # Pairing and revocation have already been checked above. A slow
            # folder, price or chat sync must not block telemetry or a command.
            if schedule:
                schedule(("metadata", pk), self.sync_metadata, pk, link, payload)
                schedule(("chat", pk), self.chat.sync, pk, link, payload.get("chat"))
            elif not preflight:
                await self.sync_metadata(pk, link, payload)
                await self.chat.sync(pk, link, payload.get("chat"))
            return True

    async def monitor(self, pk, schedule):
        peer = self.visible.get(pk)
        if not peer or not self.trusted(pk):
            return
        # One status connection per peer, never shared with transfers/writes.
        # A peer that ignores FEED returns one ordinary overview per poll.
        link = self.links.get(pk)
        failures = 0
        cadence = mesh_feed.Cadence()
        async with contextlib.AsyncExitStack() as stack:
            dial = mesh_http.OVERLAY_DIAL if peer.overlay else peer.connect_timeout
            timeout = httpx.Timeout(36, connect=dial)
            offer = self.openings.get(pk)
            warmup = None
            if (offer and offer.available(peer, link, self.here)
                    and peer.overlay and self.overlay_target(pk) == peer.ip):
                # Claim before yielding. Only the transport moves across,
                # never cookies, headers or credentials from discovery.
                stack.push_async_callback(offer.pool.retire)
                warmup = offer.warmup
                if warmup:
                    stack.push_async_callback(warmup.close)
                offer.claimed.set()
                session = offer.pool.borrow(timeout, lambda: self.trusted(pk))
            else:
                session = self.client(peer, timeout)
            client = await stack.enter_async_context(session)
            renewal = None
            if peer.overlay and self.transport is None:
                pool = mesh_http.Background(peer.direct.context)
                control = (warmup.pool if warmup else
                           mesh_http.control_pool(peer.direct))
                self.background[pk] = (peer, link, pool, control)
                self.overlay_cadences[pk] = cadence
                stack.callback(self.overlay_cadences.pop, pk, None)
                stack.push_async_callback(pool.retire)
                if not warmup:
                    stack.push_async_callback(control.retire)
                stack.callback(self.background.pop, pk, None)
                if self.center:
                    await stack.enter_async_context(control.keep_warm(
                        lambda cold: self.center.overlay_probe(pk, peer, link, cold)))
                renewal = mesh_http.Renewal()
                stack.push_async_callback(renewal.close)
            while (self.visible.get(pk) == peer and self.links.get(pk) is link
                   and self.trusted(pk) and (not peer.overlay or self.overlay_target(pk) == peer.ip)):
                prior = self.quality.get(pk, {}).get("seen")
                # A retained, pinned route can outlive both sockets. Overlap
                # the next two handshakes without renewing any peer deadline.
                if renewal:
                    control.lost.clear()
                interrupted = self.quality.get(pk, {}).get("interrupted")
                recovering = not interrupted and self.center and self.center.recovery.returning(pk)
                if (renewal and (not renewal.warmup or renewal.warmup.worker.done())
                        and (recovering or interrupted)
                        and not link.get("snapshotDenied") and peer.direct.pin and self.can_warm_control(link)):
                    renewal.warmup = mesh_overlay.Warmup(mesh_overlay.Dial(self, pk), peer.direct, control)
                attempt = time.monotonic()
                ok = await self.pull(pk, poll_client=client, schedule=schedule, cadence=cadence, renewal=renewal)
                if renewal and not ok:
                    # Time spent offline is not a sample of a healthy feed.
                    cadence.previous = None
                    await renewal.close()
                last = self.quality.get(pk, {}).get("seen")
                advanced = last is not None and last != prior
                failures = 0 if ok or advanced else min(5, failures + 1)
                # A planned stream renewal needs no extra collector cycle.
                if ok and recovering and advanced:
                    self.center.recovery.notify()
                if ok and cadence.previous is not None:
                    cadence.previous = None
                    await asyncio.sleep(.1)
                elif ok and renewal:
                    # A fresh loss on another socket may precede this
                    # overview's next poll. Don't interrupt an active feed.
                    try:
                        await asyncio.wait_for(control.lost.wait(), 2)
                    except TimeoutError:
                        pass
                else:
                    if ok:
                        await asyncio.sleep(2)
                    elif peer.overlay:
                        await asyncio.sleep(self.retry_interval(pk, failures, time.monotonic() - attempt))
                    else:
                        await asyncio.sleep(mesh_feed.retry_delay(failures, last))

    def deny_snapshot(self, pk, link):
        # A peer may have unpaired us before a signed roster update reaches
        # this host. Clearing views alone leaves the replica catalog readable
        # on restart. The marker belongs to this pairing, never to a name/IP.
        node = link["node"]
        if node not in self.studio.revoked:
            self.studio.revoked.add(node)
            # Retire outstanding polls, streams and writes for the old link.
            self.links[pk] = link = link.copy()
            self.views.forget(pk)
        if self.path and not link.get("snapshotDenied"):
            link["snapshotDenied"] = True
            try:
                self.persist(self.path, self.state)
            except OSError:
                # Still blocked in memory. Retry on the next denial.
                del link["snapshotDenied"]
                logging.warning("Could not save snapshot denial")

    async def pull(self, pk, *, poll_client=None, schedule=None, preflight=False, cadence=None, renewal=None):
        if not self.trusted(pk):
            return
        link, here, peer = self.links[pk], self.here, self.visible[pk]
        seen = self.reachable.get(pk)
        try:
            # A signed overview gives the native peer a 90 s reverse-route hint.
            # Refresh via a new signed GET even when deltas arrive continuously.
            renew_at = time.monotonic() + (40 if peer.overlay else 120)
            retire_at = renew_at + 35
            def status_headers():
                signed = self.sign(pk, "GET", OVERVIEW, studio.QUERY)
                signed["accept"] = FEED if poll_client else COMPACT
                if poll_client:
                    signed.update({"x-lab-delta": "1", "x-lab-relay": "1"})
                    if link.get("group") and self.center:
                        signed["x-lab-passive"] = "1"
                return signed

            headers = None if renewal and renewal.pending is not None else status_headers()
            opening_survey = None
            if headers and peer.overlay and poll_client and self.center and link.get("group"):
                opening_survey = self.center.opening_survey(pk)
                if opening_survey:
                    headers["x-lab-position"] = "1"
            def observe_opening():
                nonlocal opening_survey
                if opening_survey:
                    if self.reachable.get(pk) != seen and self.center:
                        self.center.observe_opening(opening_survey, pk, link, headers["x-lab-stamp"],
                                                    res.headers.get("x-lab-position"))
                    opening_survey = None

            url = self.url(peer, OVERVIEW) + "?" + studio.QUERY
            session = contextlib.nullcontext(poll_client) if poll_client else self.client(peer, peer.connect_timeout)
            # A recent local route can fail fast. A relayed TCP handshake
            # may take several normal collection intervals.
            last = self.quality.get(pk, {}).get("seen")
            timeout = 20 if peer.overlay else 5
            if peer.overlay and poll_client:
                # A fresh TLS connection over an overlay relay can take much
                # longer than a sample interval. Never extend sample lifetime.
                timeout = mesh_http.OVERLAY_DIAL
            elif cadence and last is not None and time.monotonic() - last < 180:
                timeout = 4
            async with asyncio.timeout(timeout) as deadline, session as client:
                opening = renewal or mesh_http.Renewal()
                generation = self.network_generation

                def current_route():
                    return (self.network_generation == generation and self.links.get(pk) is link
                            and self.visible.get(pk) is peer and self.here == here and self.trusted(pk)
                            and not link.get("snapshotDenied") and self.overlay_target(pk) == peer.ip)

                def reconnect():
                    if (renewal and peer.overlay and peer.direct.pin and self.transport is None
                            and self.quality.get(pk, {}).get("interrupted")
                            and not link.get("snapshotDenied") and self.returning_overlay(pk)):
                        return current_route

                def replace_silent():
                    if (self.links.get(pk) is not link or self.visible.get(pk) is not peer or self.here != here
                            or self.reachable.get(pk) != seen or not self.connected(pk)
                            or self.tail_machine(pk) or self.rpc_relay(pk)):
                        return False
                    # Mark the old sample interrupted on schedule. Keep only
                    # the transport, never a control credential or fresh time.
                    if pk in self.quality:
                        self.quality[pk]["interrupted"] = True
                    if self.center:
                        self.center.recovery.interrupted(pk)
                    self.feed.timing.mark("loss", link["node"], error="silence")
                    self.feed.notify()
                    if opening.pending is None:
                        opening.start(client, url, status_headers(), valid=reconnect())
                    return True

                async with opening.stream(client, url, headers, valid=reconnect()) as (res, headers):
                    if self.links.get(pk) is not link or self.visible.get(pk) != peer or self.here != here:
                        return
                    if (res.status_code != 200 or res.headers.get("content-encoding")
                            or not self.verified_reply(pk, headers, OVERVIEW, res)):
                        if self.links.get(pk) is link and self.visible.get(pk) == peer:
                            if self.center:
                                self.center.recovery.interrupted(pk)
                            self.reachable.pop(pk, None)
                            self.studio.learned.pop(pk, None)
                            self.feed.timing.mark("loss", link["node"], error="reply")
                            self.feed.notify()
                            if res.status_code == 403:
                                await self.workspace.receive_notice(link["key"], res)
                                if self.links.get(pk) is not link:
                                    return
                                self.deny_snapshot(pk, link)
                                # Explicit revocation is different from a link outage.
                                self.snapshots.pop(pk, None)
                                self.quality.pop(pk, None)
                                self.details.pop(pk, None)
                                if pk in self.found:
                                    self.found[pk]["accepts"] = False
                                if link.get("group"):
                                    await self.introduce(client, self.url(peer, INTRODUCE), link["key"])
                        return
                    if poll_client and res.headers.get("content-type") == FEED:
                        async for frame in status_frames(res, res.headers.get("x-lab-delta") == "1"):
                            if renewal and renewal.ready:
                                if not renewal.dial_failed(transport_loss):
                                    return True
                                renew_at = time.monotonic() + 3
                            if renewal and time.monotonic() >= retire_at:
                                # Retire only the original. A replacement still
                                # in flight has its own signed request and timer.
                                return True
                            if not await self.accept_status(pk, peer, here, link, frame, schedule, stream=True):
                                return
                            observe_opening()
                            if renewal:
                                renewal.verified()
                            if time.monotonic() >= renew_at:
                                if not renewal:
                                    return True
                                # Renewal retains its own nonce and response.
                                # Keep consuming this verified stream during dial.
                                if renewal.pending is None:
                                    renewal.start(client, url, status_headers())
                                renew_at = time.monotonic() + 40
                            current = self.reachable.get(pk)
                            if current is not None and current != seen:
                                seen = current
                                gap = cadence.observe(seen) if cadence else (16 if peer.overlay else 8)
                                if cadence and peer.overlay:
                                    # The display can expire earlier. Avoid
                                    # tearing down a usable slow transport.
                                    gap = max(gap, 8)
                                if peer.overlay and renewal:
                                    renewal.watch_gap(deadline, gap, retire_at - time.monotonic(), replace_silent)
                                else:
                                    deadline.reschedule(asyncio.get_running_loop().time() + gap)
                        # A clean EOF during renewal need not pay for a third dial.
                        if renewal and renewal.pending is not None:
                            return True
                        return
                    buf = bytearray()
                    async for chunk in res.aiter_bytes():
                        if len(buf) + len(chunk) > 2 * 1024**2 + studio.MAX_BYTES:
                            return
                        buf.extend(chunk)
                    if res.headers.get("content-type") == COMPACT:
                        buf = expand_overview(buf)
            ok = await self.accept_status(pk, peer, here, link, buf, schedule, preflight=preflight)
            if ok:
                observe_opening()
                if renewal:
                    renewal.verified()
            return ok
        except (httpx.HTTPError, TimeoutError, OSError, KeyError, ValueError, TypeError, RecursionError) as exc:
            # A restarted listener has a new public leaf. Retire only the
            # exact failed route, never a concurrent renewal or a newer poll.
            if (peer.overlay and self.direct and mesh_http.certificate_changed(exc)
                    and self.links.get(pk) is link and self.visible.get(pk) is peer
                    and self.here == here and self.reachable.get(pk) == seen):
                self.routes.pop(pk, None)
                link.pop("overlayTLS", None)
                self.refresh_routes()
                return
            if (not transport_loss(exc) or self.links.get(pk) is not link or self.visible.get(pk) != peer
                    or self.here != here or self.reachable.get(pk) not in (None, seen)):
                return
            # Do this before seeking an alternative. Other failed peers in
            # the same poll must not fall back to this stale advertisement.
            if not (renewal and renewal.pending is not None and self.quality.get(pk, {}).get("interrupted")):
                self.feed.timing.mark("loss", link["node"], error=type(exc).__name__)
            if (self.reachable.get(pk) == seen and pk in self.quality
                    and not self.quality[pk].get("interrupted")):
                self.quality[pk]["interrupted"] = True
                if self.center:
                    self.center.recovery.interrupted(pk)
                self.feed.notify()
            if renewal and renewal.pending is not None:
                # A lost primary must not cancel the new, independent dial.
                # Re-enter the normal verification path with the original nonce.
                return True
            # Prefer an available native Tailscale fallback to a relay.
            native = self.tail_machine(pk)
            if not (peer.direct and native) and await self.read_failover(pk, link, peer, here, seen, exc):
                return
            if (peer.overlay or not native) and self.connected(pk):
                # A transient read failure never refreshes the last verified time
                # or counts as a successful preflight for a write.
                return
            # Only a host owns a route table. A Shortcut has a pinned
            # identity and tries its own alternatives in refresh(). Rebuilding
            # its routes here would erase that identity and stop discovery.
            if peer.overlay and not native and pk in self.routes:
                # Retry the already authenticated TLS route until its original
                # expiry. A timeout cannot extend the route or grant freshness.
                return
            if self.direct is not None and peer.direct and self.visible.get(pk) == peer:
                if self.withdraw_direct(pk, peer):
                    # Only this read-only poll may be attempted on a second path.
                    return await self.pull(pk, schedule=schedule, preflight=preflight)
            return

    def device_sources(self, *, dashboard=False):
        relayed = self.members(telemetry=dashboard)
        for pk, link in self.links.items():
            if link["node"] in relayed and relayed[link["node"]].online:
                continue
            name = studio.display_name(link["name"], self.details.get(pk))
            yield link["node"], name, self.connected(pk), self.snapshots.get(pk, []), None, self.quality.get(pk)
        known = {link["node"] for link in self.links.values()}
        for member in relayed.values():
            if member.node in known and not member.online:
                continue
            channel = self.fast(member.route)
            direct = channel and member.sample is channel.quality.get(channel.pk)
            via = None if direct else member.route.nodes[-2]
            yield member.node, member.name, member.online, member.rows, via, member.sample

    def shared_nodes(self, *, dashboard=False):
        return [dict(nodeId=node, name=name) | ({"via": via} if dashboard and via else {})
                for node, name, online, _, via, _ in self.device_sources(dashboard=dashboard) if online]

    def snapshot_nodes(self):
        online = {m.node for m in self.members().values() if m.online}
        covered = self.center.catalog.covered_inventories() if self.center and self.center.ready() else set()
        return [dict(nodeId=link["node"], name=studio.display_name(link["name"], self.views.host(pk)),
                     snapshotAt=int(self.views.devices(pk)[0])) | self.views.catalog_hints(pk) |
                ({"studioMaterials": True} if link["node"] in covered else {})
                for pk, link in self.links.items()
                if link["node"] not in online and not self.connected(pk) and self.can_snapshot(pk)]

    def devices(self, dashboard=False):
        result = []
        by_node = {link["node"]:pk for pk, link in self.links.items()}
        for node, name, online, rows, via, q in self.device_sources(dashboard=dashboard):
            pk = by_node.get(node)
            if dashboard and pk and not via and not online:
                if not self.can_snapshot(pk):
                    continue
                stamp, saved = self.views.devices(pk)
                # Never present live panels or sensor readings from a disconnected peer.
                if saved is not None:
                    rows = saved
                elif self.views.started:
                    continue
                if stamp and (not q or stamp > q["stamp"]):
                    q = dict(stamp=stamp, delay=0, gaps=0)
                name = studio.display_name(self.links[pk]["name"], self.views.host(pk))
            prior = {v["id"]: v for v in self.views.devices(pk)[1] or []} if dashboard and pk else {}
            for row in device_support.devices(rows):
                # Keep the owning installation's ID even when the path changes.
                device = row | dict(id="@" + node + ":" + row["id"], name=row["name"] + " · " + name,
                                    meshHost=name, nativeName=row["name"], meshNode=node, meshOnline=online)
                if via:
                    device["meshVia"] = via
                if q:
                    now = time.time()
                    age = int(studio.sample_age(q, now))
                    if online:
                        adjusted = studio.display_time(q, row, now, age)
                        if adjusted is not None:
                            device.update(canReprint=False, jobId=None)
                            if dashboard:
                                device["updated"] = adjusted
                        if age >= 10 or q.get("interrupted"):
                            # Legacy views and MCP may not pass through the
                            # studio projection. Membership is not telemetry.
                            device.update(lastState=row.get("state"), state="OFFLINE", online=False,
                                          connection="stale", canReprint=False, jobId=None, errors=[])
                    device["meshQuality"] = dict(age=age, delay=q["delay"], gaps=q["gaps"],
                        slow=age >= 10 or q["delay"] > 4, reconnecting=not online and age < 180)
                    if dashboard and q.get("interrupted"):
                        device["meshQuality"]["interrupted"] = True
                    if not online:
                        device["lastState"] = row.get("state")
                if not online:
                    device.update(online=False, state="OFFLINE", connection="offline",
                                  canReprint=False, printQueue=None, jobId=None, errors=[])
                studio_queue_view.observation(device, prior.get(row["id"]))
                result.append(device)
        return result

    def fast(self, route):
        channel = self.shortcuts.get(route.nodes[-1])
        if channel and channel.member.route == route and channel.connected(channel.pk):
            return channel

    def members(self, *, telemetry=False):
        rows = self.studio.indirect(telemetry=telemetry)
        for node, channel in list(self.shortcuts.items()):
            if channel.connected(channel.pk):
                sample = channel.quality.get(channel.pk)
                candidate = rows.get(node)
                if telemetry and candidate and candidate.route.seal == channel.member.route.seal:
                    # Shortcut authorization may outlast its last device frame.
                    gateway = next((k for k, link in self.links.items()
                                    if link["node"] == candidate.route.nodes[1]), None)
                    if studio.prefer_telemetry(sample, candidate, self.quality.get(gateway), time.time()):
                        continue
                rows[node] = replace(channel.member, rows=channel.snapshots[channel.pk],
                                     online=True, sample=sample)
        return rows

    def discover_shortcuts(self, schedule):
        now = time.monotonic()
        members = self.studio.indirect() if self.tls_enabled and self.direct.alive else {}
        for node, channel in list(self.shortcuts.items()):
            if not channel.authorized():
                self.shortcuts.pop(node)
                self.next_attempt.pop(node, None)
        self.next_attempt = {n:t for n,t in self.next_attempt.items() if n in members or n in self.shortcuts}
        registered = {link["node"]: pk for pk, link in self.links.items()}
        for node, member in members.items():
            if not member.online or not member.contact:
                continue
            if node in registered:
                # Use a signed, relayed address to attempt the normal pinned
                # challenge. Save it only after a new authenticated response.
                pk = registered[node]
                link = self.links[pk]
                if (link.get("group") and pk not in self.visible
                        and (not link.get("overlay") or self.backoff.get(link["overlay"], 0) > now
                             or self.overlay_retry(pk)[1] > now)):
                    ip = self.workspace.route_hint(pk, member.contact)
                    if ip and ip != self.surge_ip:
                        self.reverse_hints[pk] = (link, now + 90, ip)
                continue
            if node in self.shortcuts:
                self.shortcuts[node].member = member
                self.shortcuts[node].until = now + 180
            elif now >= self.next_attempt.get(node, 0):
                self.next_attempt[node] = now + 30
                try:
                    channel = Shortcut(self, member)
                    self.shortcuts[node] = channel
                    self.next_attempt[node] = now
                except (ValueError, TypeError, ssl.SSLError, lan_mesh.InvalidSignature,
                        lan_mesh.x509.UnsupportedGeneralNameType,
                        lan_mesh.x509.DuplicateExtension, lan_mesh.UnsupportedAlgorithm,
                        lan_mesh.x509.ExtensionNotFound, lan_mesh.x509.InvalidVersion):
                    continue
        for node, channel in self.shortcuts.items():
            if now >= self.next_attempt.get(node, 0):
                schedule(("shortcut", node), channel.refresh)

    async def run(self):
        # Slow discovery or a sleeping laptop must never hold up an active host.
        tasks = {}
        if self.direct:
            tasks["lan"] = asyncio.create_task(self.direct.run())

        tasks['resident'] = asyncio.create_task(self.chat.bridge.run())
        next_proxy = 0
        monitors = {}

        def schedule(key, fn, *args):
            if key not in tasks:
                work = asyncio.create_task(fn(*args))
                tasks[key] = work
                work.add_done_callback(lambda task: tasks.pop(key, None))

        try:
            while True:
                self.wake.clear()
                delay = 2.5
                # Interrupt a blackholed bootstrap as well as an established
                # monitor. A successful /hello may still own the handoff.
                for pk, dial in list(self.dialing.items()):
                    task = tasks.get(("overlay", pk))
                    if task and (not dial.current() or pk in self.visible and pk not in self.openings):
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                for pk in list(self.overlay_failures):
                    self.overlay_retry(pk)
                # A blackholed socket on the old Wi-Fi must not occupy the
                # monitor slot after a route, pairing or local address change.
                for pk, (local, peer, link) in list(monitors.items()):
                    task = tasks.get(("pull", pk))
                    if not task:
                        del monitors[pk]
                    elif (local != self.here or peer != self.visible.get(pk)
                          or link is not self.links.get(pk) or not self.trusted(pk)):
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        del monitors[pk]
                if sys.platform == "darwin" and not self.tail and time.monotonic() >= next_proxy:
                    next_proxy = time.monotonic() + 45
                    schedule("surge", self.refresh_proxy)
                if self.available and not self.paused:
                    self.discover_shortcuts(schedule)
                    voters = self.center.recovery.voter_hosts() if self.center else set()
                    for pk in sorted(self.links, key=lambda key: key not in voters):
                        if (pk not in self.visible and self.tls_enabled and self.direct.alive
                                and self.overlay_target(pk)):
                            wait = self.overlay_retry(pk)[1] - time.monotonic()
                            if wait > 0:
                                delay = min(delay, wait)
                            else:
                                schedule(("overlay", pk), self.probe_overlay, pk, True)
                        if pk not in monitors and self.trusted(pk):
                            monitors[pk] = self.here, self.visible[pk], self.links[pk]
                            schedule(("pull", pk), self.monitor, pk, schedule)
                    now = time.monotonic()
                    # If a LAN-only pairing later joins a tailnet, learn the
                    # Tailscale machine ID without repeatedly probing every
                    # member while a known laptop sleeps.
                    missing = self.tail and now >= self.next_alias_search and any(
                        pk.startswith("lan_") and pk not in self.visible for pk in self.links
                    )
                    if (self.search_until > now or missing) and now >= self.next_search:
                        self.next_search = now + 6
                        if missing:
                            self.next_alias_search = now + 60
                        peers = [p for p in self.visible.values() if not p.direct]
                        if peers:
                            self.offset %= len(peers)
                            window = (peers[self.offset:] + peers[:self.offset])[:MAX_PEERS]
                            self.offset = (self.offset + MAX_PEERS) % len(peers)
                            for peer in window:
                                schedule(("probe", peer.id), self.probe, peer)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), delay)
        finally:
            for task in list(tasks.values()):
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    def can_snapshot(self, pk):
        """An offline dashboard may read its own pairing's cache, never use it for routing."""
        host = self.state.get("host")
        link = self.links.get(pk)
        hit = self.found.get(pk)
        return bool(self.key and link and host and host[2] == self.identity.get("nodeId")
                    and (not self.here or host == identify(self.here, host[2]))
                    and link["node"] not in self.studio.revoked
                    and link["node"] not in self.state.get("removed", ())
                    and (pk not in self.visible or self.visible[pk].owner == link["owner"])
                    and (not hit or (hit["node"] == link["node"] and hit["key"] == link["key"])))

    async def forward(self, node, path, req):
        if target := HOST_ROUTE.fullmatch(path):
            if (target[1] != node or req.scope.get("labtender.mcp") or not self.workspace.log
                    or not any(v["node"] == node and v.get("group") == self.workspace.log.group
                               for v in self.links.values())):
                raise HTTPException(403, "仅可管理本工作室的有效成员")
        if path.startswith(AGENT) and not req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        if (path in (studio_store.RPC, studio_chat.SYNC, START_LOCK, DATASET, REPORT, "/manage/material-prices", "/manage/material-purchases", "/manage/studio-directories", "/manage/roll-weights", "/manage/branding") or replica_path(path) or path.startswith(compute.WORK)
                or (path == OVERVIEW and req.scope["query_string"])
                or not permitted(req.method, path) or not NODE.fullmatch(node)):
            raise HTTPException(404)
        pk = next((k for k, v in self.links.items() if v["node"] == node), None)
        if pk:
            cached = await self.views.proxy(pk, path, req)
            if cached is not None:
                return cached
        if (pk and self.links[pk].get("group") and not self.connected(pk)
                and device_operation(req.method, path)):
            relay = self.studio.indirect(management=bool(target)).get(node)
            if target and not relay:
                ordinary = self.studio.indirect().get(node)
                if ordinary and (reason := self.studio.management_blocker(ordinary.route.nodes)):
                    raise HTTPException(503, reason)
            if relay and relay.online:
                return await self.send_device(relay.route, path, req)
        if pk:
            if target and self.connected(pk):
                if reason := self.studio.management_blocker((self.identity["nodeId"], node)):
                    raise HTTPException(503, reason)
            return await self.send_device(pk, path, req)
        if not device_operation(req.method, path):
            raise HTTPException(404)
        member = self.members().get(node)
        if not member or not member.online:
            raise HTTPException(503, "对方节点未连接")
        return await self.send_device(member.route, path, req)

    async def send_device(self, target, path, req, body=None, upstream=None):
        route = target if isinstance(target, studio.Route) else None
        if route and not upstream and not HOST_ROUTE.fullmatch(path) and device_operation(req.method, path) and (channel := self.fast(route)):
            # Never retry a submitted write. A failed read-only preflight can
            # still choose the original route before consuming the request body.
            if req.method == "GET" or await channel.check():
                try:
                    return await channel.send_device(channel.pk, path, req, body)
                except HTTPException as exc:
                    if req.method != "GET" or exc.status_code not in (502, 503):
                        raise
                    channel.failed()
        pk, wire = self.hop(route, path) if route else (target, path)
        if not self.connected(pk):
            raise HTTPException(503, "对方节点未连接")
        peer, link, here = self.visible[pk], self.links[pk], self.here
        seen = self.reachable.get(pk)

        def valid():
            return (self.here == here and self.trusted(pk) and self.links.get(pk) is link and self.visible.get(pk) == peer
                    and (not upstream or upstream())
                    and (not route or self.studio.gateway(route, management=bool(HOST_ROUTE.fullmatch(path))) == pk))

        if body is None:
            body = await payload(req, path)
        if not route and req.method == "GET" and self.files and not req.scope["query_string"]:
            cached = await self.files.task_asset(pk, path)
            if not valid():
                raise HTTPException(403)
            if cached is not None:
                return cached
        if not valid():
            raise HTTPException(403)
        if req.method == "POST" and path != studio_store.RPC and (not await self.pull(pk, preflight=True) or not valid()):
            raise HTTPException(503, "无法核对对方节点，操作未发送")
        if route and req.method == "POST":
            _, wire = self.hop(route, path)
        url = httpx.URL(self.url(peer, wire), query=req.scope["query_string"] or None)
        query = url.query.decode("ascii")
        headers = self.sign(pk, req.method, wire, query, req.headers.get("x-labtender-filename", ""), body)
        if upstream and route and member_rpc(req.method, path):
            if wire == path:
                raise HTTPException(503, "中转计算需要升级目标主机")
            for key in ("x-lab-work-stamp", "x-lab-work-tag"):
                headers[key] = req.headers.get(key, "")
        if upstream and req.method == "GET" and path in REPLICA_GET and req.headers.get("accept") == view_cache.PACKED:
            headers["accept"] = view_cache.PACKED
            if KEY.fullmatch(req.headers.get("x-lab-base", "")):
                headers["x-lab-base"] = req.headers["x-lab-base"]
        if path.endswith("/live"):
            headers["accept"] = "application/octet-stream"
            if self.congested(pk) or req.headers.get("x-lab-slow") == "1":
                headers["x-lab-slow"] = "1"
        client = self.client(peer, httpx.Timeout(95 if req.method == "POST" else 25, connect=peer.connect_timeout))
        try:
            request = client.build_request(req.method, url, headers=headers, content=body)
            if req.method == "POST":
                self.writing[pk] = self.writing.get(pk, 0) + 1
            try:
                # Leave room for a new read path before the camera watchdog.
                # The body keeps the longer timeout for sparse preview frames.
                if req.method == "GET" and path.endswith("/live") and not route and not upstream:
                    async with asyncio.timeout(18 if peer.overlay else 8):
                        res = await client.send(request, stream=True)
                else:
                    res = await client.send(request, stream=True)
            finally:
                if req.method == "POST":
                    self.views.invalidate(pk)
                    self.writing[pk] -= 1
                    if not self.writing[pk]:
                        del self.writing[pk]
        except (httpx.HTTPError, OSError) as exc:
            await client.aclose()
            if (req.method == "GET" and not route and not upstream and device_operation("GET", path)
                    and (alternate := await self.read_failover(pk, link, peer, here, seen, exc,
                                                               management=bool(HOST_ROUTE.fullmatch(path))))):
                return await self.send_device(alternate, path, req, body)
            # Never retry a printer command on a network failure.
            raise HTTPException(502, "连接中断，请先核对设备和队列状态") from None

        if not valid() or not self.verified_reply(pk, headers, wire, res):
            await res.aclose()
            await client.aclose()
            raise HTTPException(502, "未收到对方节点确认，请核对设备和队列状态")

        async def stream():
            remember = (peer.overlay and not route and path == "/api/v1/print-history"
                        and req.method == "GET" and res.status_code == 200 and not upstream
                        and not req.scope.get("labtender.mcp") and not res.headers.get("content-encoding")
                        and req.query_params.get("limit") == "10" and set(req.query_params) == {"device", "limit"}
                        and len(query) < 256)
            buf = bytearray()
            try:
                async for chunk in res.aiter_raw():
                    if remember:
                        remember = len(buf)+len(chunk) <= 128*1024
                        if remember:
                            buf.extend(chunk)
                    if not valid():
                        return
                    yield chunk
                if remember and valid() and mime == "application/json" and self.can_snapshot(pk):
                    device = req.query_params["device"]
                    if TOKEN.fullmatch(device):
                        name = "history/" + device
                        with contextlib.suppress(*view_cache.ERRORS):
                            data = view_cache.projection(name, bytes(buf), link["node"])
                            self.views.save(pk, name, view_cache.Record(data, time.time(), True))
            finally:
                await res.aclose()
                await client.aclose()

        mime = res.headers.get("content-type", "").split(";")[0]
        if upstream and path in REPLICA_GET and mime in (view_cache.PACKED, view_cache.SAME):
            pass
        elif mime not in ("application/json", "application/octet-stream", "image/png",
                        "image/jpeg", "video/mp4", "application/gzip"):
            mime = "application/octet-stream"
        safe = {"Content-Type": mime, "X-Content-Type-Options": "nosniff"}
        if res.headers.get("content-encoding") == "gzip":
            safe["Content-Encoding"] = "gzip"
        if path.endswith("/download"):
            disposition = res.headers.get("content-disposition", "")
            safe["Content-Disposition"] = (disposition if re.fullmatch(
                r"attachment; filename\*=UTF-8''[A-Za-z0-9_.%~-]{1,600}", disposition) else "attachment")
        return StreamingResponse(stream(), status_code=res.status_code, headers=safe)

    def install(self, admin):
        self.chat.install(admin)
        @admin.get("/manage/control")
        async def control(req: Request):
            return dict(nodeId=self.identity["nodeId"], name=self.identity.get("name"),
                        locationName=self.identity.get("locationName"), revision=self.identity.get("revision"),
                        **self.network_status(req))

        @admin.post("/manage/network")
        async def network(req: Request):
            if not self.path or not self.key:
                raise HTTPException(409, "未开启工作室连接")
            return self.network_edit(await settings_body(req), req)

        def managed_status(req, data):
            data.update(self.network_status(req))
            if (req.client.host != "127.0.0.1" and not req.scope.get("labtender.remote")):
                data["canOverlayOnly"] = False
                if group := data.get("workspace"):
                    data["workspace"] = {k: group[k] for k in (
                        "local", "members", "group", "revoked") if k in group} | {"readOnly": True}
            return data

        @admin.get("/manage/mesh")
        async def directory(req: Request):
            return managed_status(req, self.status())

        @admin.post("/manage/mesh")
        async def edit(req: Request):
            if not self.path:
                raise HTTPException(403, "模拟模式不连接其他节点")
            data = await settings_body(req)
            if (req.client.host != "127.0.0.1" and not req.scope.get("labtender.remote")) and (
                    data.get("action") in ("enableOverlay", "overlayOnly", "pause") or self.overlay_only or self.paused
                    or self.workspace.log and data.get("action") == "disable"):
                raise HTTPException(403, "请在本机管理工作室身份和连接范围")
            if req.scope.get("labtender.remote") and data.get("action") in ("lan","pause","overlayOnly","keep"):
                self.network_edit(data, req)
                return managed_status(req, self.status())
            return managed_status(req, self.change(data))

        @admin.post("/manage/workspace")
        async def membership(req: Request):
            if (not self.path or (req.client.host != "127.0.0.1" and not req.scope.get("labtender.remote"))
                    or TUNNEL in req.scope or req.scope.get("labtender.mcp")):
                raise HTTPException(403)
            data = await settings_body(req, limit=studio_members.MAX_PACKET)
            if self.center:
                return await self.center.membership(data)
            return self.workspace.change(data)

        @admin.api_route("/manage/mesh/peer/{node}/{path:path}", methods=["GET", "POST"])
        async def route(node: str, path: str, req: Request):
            return await self.forward(node, "/" + path, req)


async def settings_body(req, *, limit=4096):
    """Discovery and pairing accept small JSON objects, never file payloads."""
    body = bytearray()
    async for chunk in req.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "请求内容过大")
        body.extend(chunk)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(400, "请求格式有误") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "请求格式有误")
    return data


async def payload(req, path):
    if req.method == "GET":
        return b""
    upload = is_upload(path)
    if req.headers.get("content-type") != ("application/octet-stream" if upload else "application/json"):
        raise HTTPException(415)
    return await read_upload(req, LIMIT if upload else studio_store.LIMIT if path == studio_store.RPC
                             else studio_chat.LIMIT if path == studio_chat.SYNC else 65536)

class Shortcut(Mesh):
    """Ephemeral device-only channel. Never saved, advertised or used as a gateway."""

    def __init__(self, room, member):
        super().__init__(None, room.identity, None)
        self.parent, self.member = room, member
        self.until = time.monotonic() + 180
        self.key = room.key
        self.pk = "fast_" + member.node
        self.here = Machine("fast_" + room.identity["nodeId"], room.direct.pin, "", "")
        data = member.contact
        der = base64.b64decode(data["cert"], validate=True)
        self.context = lan_mesh.pinned(der)
        self.remote = Machine(self.pk, hashlib.sha256(der).hexdigest(), "", member.name)
        self.state = dict(host=identify(self.here, room.identity["nodeId"]),
                          links={self.pk: dict(node=member.node, owner=self.remote.owner,
                                               key=data["key"], name=member.name)})
        self.gateway_key, = [k for k, v in room.links.items() if v["node"] == member.route.nodes[1]]
        self.gateway_link = room.links[self.gateway_key]
        self.seen = room.seen
        self.kind = "tailscale"
        self.failures = 0

    def authorized(self):
        r, m = self.parent, self.member
        if (not r.available or not r.tls_enabled or not r.direct.alive or r.key is not self.key
                or not self.here or r.direct.pin != self.here.owner or r.shortcuts.get(m.node) is not self
                or r.links.get(self.gateway_key) is not self.gateway_link
                or r.studio.blocked().intersection(m.route.nodes)
                or any(v["node"] == m.node for v in r.links.values())):
            return False
        current = r.studio.indirect().get(m.node)
        if current:
            return current.online and current.route == m.route and current.contact == m.contact
        # Only bridge outages get a short grace period. Never renew it from
        # the shortcut itself or ignore an explicit withdrawal or key change.
        return (not r.connected(self.gateway_key) and r.can_snapshot(self.gateway_key)
                and time.monotonic() < self.until and self.pk in self.snapshots
                and not any(r.connected(k) and m.node in items for k, items in r.studio.learned.items()))

    def options(self):
        r, m = self.parent, self.member
        for ip, hint in list(r.direct.hints.items()):
            if (r.lan_enabled and hint.node == m.node and hint.key == m.contact["key"] and hint.pin == self.remote.owner
                    and r.direct.local(ip) == hint.source and hint.source):
                yield hint
                break
        ip = m.contact["ip"]
        try:
            if ipaddress.IPv4Address(ip) not in NET:
                return
        except ValueError:
            return
        if r.overlay_candidate(ip):
            yield lan_mesh.Route(None, ip, m.node, m.contact["key"], self.remote.owner, self.context)

    def incoming_peer(self, req):
        r = self.parent
        dest, port = req.scope["server"]
        if (not self.here or req.scope.get(lan_mesh.TLS_MARKER) != self.here.owner or port != lan_mesh.PORT
                or "origin" in req.headers or req.headers.get("x-lab-to") != self.here.id
                or req.headers.get("x-lab-from") != self.pk):
            return None
        if r.direct.forwarded(req.scope):
            dest = r.surge_ip
        if req.headers.get("host") != f"{dest}:{port}":
            return None
        return self.remote

    def inbound_valid(self, peer, req):
        return self.authorized() and self.incoming_peer(req) == peer

    def trusted(self, pk):
        return pk == self.pk and self.authorized() and pk in self.visible

    def connected(self, pk):
        return self.trusted(pk) and pk in self.snapshots and time.monotonic() - self.reachable.get(pk, -100) < 16

    def failed(self):
        self.reachable.clear()
        self.failures = min(4, self.failures + 1)
        self.parent.next_attempt[self.member.node] = time.monotonic() + 2 ** self.failures

    async def check(self):
        try:
            async with asyncio.timeout(5):
                if await self.pull(self.pk) and self.connected(self.pk):
                    return True
        except TimeoutError:
            pass
        self.failed()
        return False

    async def refresh(self):
        async with self.parent.shortcut_slots:
            if not self.authorized():
                return
            routes = list(self.options())
            for route in routes:
                peer = Machine(self.pk, self.remote.owner, route.ip, self.remote.name, route)
                if self.visible.get(self.pk) != peer:
                    self.visible[self.pk] = peer
                    self.reachable.clear()
                if await self.check():
                    self.kind = "lan" if route.source else "tailscale"
                    self.failures = 0
                    self.parent.next_attempt[self.member.node] = time.monotonic() + 4
                    return
            if not routes:
                self.failed()
