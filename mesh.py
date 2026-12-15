"""Opt-in, one-hop Labtender links over Tailscale. No remote configuration or MCP."""
import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import time
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, Request
from starlette.responses import JSONResponse, Response, StreamingResponse

import peer_details
from new_jobs import read_upload
from jobs import LIMIT

NET = ipaddress.IPv4Network("100.64.0.0/10")
PORT = 8080
PREFIX = "/mesh/v1"
OVERVIEW = "/api/v1/overview"
TEMPLATES = "/manage/shared-templates"
TUNNEL = "labtender.mesh"
CALLER = "labtender.peer"
BACKUP = "/manage/replica/manifest"
BLOCK = re.compile(r"/manage/replica/[a-f0-9]{64}/[0-9]{1,8}")


def replica_path(path):
    return path == BACKUP or BLOCK.fullmatch(path) is not None


MAX_PEERS = 12
MAX_AGE = 25
TOKEN = re.compile("[a-zA-Z0-9_-]{1,96}")
NODE = re.compile("[a-f0-9]{32}")
KEY = re.compile("[a-f0-9]{64}")
READ = re.compile(
    r"/api/v1/(?:overview|files|materials|print-timeline|print-history(?:/[0-9]+(?:/archive(?:/(?:info|cover|top|paths|download))?)?)?"
    r"|devices/[a-zA-Z0-9_-]+/(?:live|(?:job/[0-9a-f]{24}|queue/[0-9]+)(?:/(?:info|cover|top|paths))?))"
)
FILE_DOWNLOAD = re.compile(r"/manage/files/(?:job/[a-zA-Z0-9_-]+/[a-f0-9]{24}|queue/[a-zA-Z0-9_-]+/[0-9]+|staged/[a-f0-9]{64})/download")
WRITE = re.compile(
    r"/manage/(?:light|sound|speed|jobs/(?:upload|discard|paths|photo/start)"
    r"|reprint/(?:queue|prepare|start|bed(?:/(?:label|discard))?))"
)
UPLOAD = "/manage/jobs/upload"
LOCAL_STAGE = "/manage/files/local-stage"
STAGED_PREVIEW = re.compile(r"/manage/files/staged/[a-f0-9]{64}/[1-9][0-9]{0,3}(?:/(?:cover|top|paths))?")


def permitted(method, path):
    if method == "GET":
        return bool(READ.fullmatch(path) or FILE_DOWNLOAD.fullmatch(path)
                    or STAGED_PREVIEW.fullmatch(path) or path == TEMPLATES or replica_path(path))
    return bool(method == "POST" and (WRITE.fullmatch(path) or path == LOCAL_STAGE))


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
    try:
        raw = subprocess.check_output(
            [str(exe), "status", "--json"], timeout=4, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


@dataclass(frozen=True)
class Machine:
    id: str
    owner: str
    ip: str
    name: str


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


class Mesh:
    def __init__(self, path, identity, persist, transport=None):
        self.path, self.identity, self.persist = path, identity, persist
        self.transport = transport
        self.files = None
        self.state = json.loads(path.read_bytes()) if path and path.exists() else {}
        self.key = X25519PrivateKey.from_private_bytes(bytes.fromhex(self.state["secret"])) if self.state else None
        self.here, self.visible, self.backend = None, {}, None
        self.last = self.search_until = 0
        self.found = {}
        self.seen = {}
        self.snapshots = {}
        self.details = {}
        self.replication = None
        self.reachable = {}
        self.next_search = 0
        self.offset = 0
        self.wake = asyncio.Event()
        self.pending = asyncio.Semaphore(6)

    @property
    def links(self):
        return self.state.get("links", {})

    @property
    def available(self):
        return bool(self.key and self.here and time.monotonic() - self.last < MAX_AGE
                    and self.state["host"] == identify(self.here, self.identity["nodeId"]))

    def update(self, here, visible, backend=None):
        self.backend = backend
        changed = self.here != here or self.visible != visible
        if self.here != here:
            self.found.clear()
            self.reachable.clear()
        # Keep offline printer names, never their previous "connected" status.
        for pk, before in self.visible.items():
            if before != visible.get(pk):
                self.found.pop(pk, None)
                self.reachable.pop(pk, None)
        self.here, self.visible, self.last = here, visible, time.monotonic()
        if here and self.key and not self.available:
            self.snapshots.clear()
            self.details.clear()
        for pk, link in self.links.items():
            if pk in visible and visible[pk].owner != link["owner"]:
                self.forget(pk)
        if changed:
            self.next_search = 0
            self.wake.set()

    def forget(self, pk):
        self.found.pop(pk, None)
        self.snapshots.pop(pk, None)
        self.details.pop(pk, None)
        self.reachable.pop(pk, None)

    def trusted(self, pk):
        link = self.links.get(pk)
        peer = self.visible.get(pk)
        hit = self.found.get(pk)
        return bool(self.available and link and peer and peer.owner == link["owner"]
                    and (not hit or (hit["key"] == link["key"] and hit["node"] == link["node"])))

    def connected(self, pk):
        return self.trusted(pk) and time.monotonic() - self.reachable.get(pk, -100) < 12

    def incoming_peer(self, req):
        dest, port = req.scope["server"]
        if (not self.available or dest != self.here.ip or port != PORT
                or req.headers.get("host") != f"{dest}:{PORT}"
                or "origin" in req.headers):
            return None
        peer = self.visible.get(req.headers.get("x-lab-from"))
        if peer and req.client.host == peer.ip and req.headers.get("x-lab-to") == self.here.id:
            return peer
        return None

    def hello(self, req):
        peer = self.incoming_peer(req)
        if not peer:
            return Response(status_code=403)
        return JSONResponse(dict(protocol=1, node=self.identity["nodeId"], key=public(self.key),
                                 accepts=self.trusted(peer.id) and
                                 self.links[peer.id]["key"] == req.headers.get("x-lab-key")),
                            headers={"Cache-Control": "no-store"})

    @cached_property
    def ssl_context(self):
        # httpx initializes its CA store even for HTTP over the Tailscale tunnel.
        # Avoid reloading certificates on every peer poll.
        return ssl.create_default_context()

    def client(self, here, timeout):
        transport = self.transport or httpx.AsyncHTTPTransport(
            local_address=here.ip, retries=0, trust_env=False, verify=self.ssl_context,
        )
        return httpx.AsyncClient(transport=transport, trust_env=False, timeout=timeout,
                                 follow_redirects=False, headers={"Accept-Encoding": "identity"})

    def headers(self, peer):
        return {"x-lab-from": self.here.id, "x-lab-to": peer.id, "x-lab-key": public(self.key)}

    async def probe(self, peer):
        async with self.pending:
            if not self.available or self.visible.get(peer.id) != peer:
                return
            key = self.key
            try:
                async with asyncio.timeout(3), self.client(self.here, 2) as client:
                    url = f"http://{peer.ip}:{PORT}{PREFIX}/hello"
                    async with client.stream("GET", url, headers=self.headers(peer)) as res:
                        if res.status_code != 200 or res.headers.get("content-encoding"):
                            return
                        buf = bytearray()
                        async for chunk in res.aiter_bytes():
                            if len(buf) + len(chunk) > 1024:
                                return
                            buf.extend(chunk)
                data = json.loads(buf)
                if (data["protocol"] != 1 or not NODE.fullmatch(data["node"])
                        or data["node"] == self.identity["nodeId"] or not KEY.fullmatch(data["key"])
                        or data["key"] == public(key) or self.key is not key
                        or not self.available or self.visible.get(peer.id) != peer):
                    return
                key.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(data["key"])))
                link = self.links.get(peer.id)
                if link and (data["key"] != link["key"] or data["node"] != link["node"]):
                    self.forget(peer.id)
                self.found[peer.id] = dict(machine=peer, key=data["key"], node=data["node"],
                                           accepts=data["accepts"] is True, at=time.monotonic())
            except (httpx.HTTPError, TimeoutError, TypeError, ValueError, KeyError, OSError, RecursionError):
                return

    def status(self, search=True):
        if search and self.available:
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
                             approved=bool(known), requesting=bool(hit and hit["accepts"]),
                             changed=changed, online=bool(hit and not changed),
                             connected=not changed and self.connected(pk)))
        return dict(enabled=bool(self.key), ready=bool(self.here and time.monotonic()-self.last < MAX_AGE),
                    mismatch=bool(self.key and self.here and not self.available),
                    backend=self.backend, key=public(self.key) if self.key else "",
                    name=self.here.name if self.here else "",
                    peers=rows)

    def topology(self):
        """Project approved, direct links only. Viewing the map never starts discovery."""
        state = self.status(search=False)
        peers = []
        for peer in state["peers"]:
            if not peer["approved"]:
                continue
            summary = {k: peer[k] for k in (
                "node", "name", "connected", "changed", "online", "requesting"
            )}
            # Don't expose pairing keys, addresses or job data. A missing snapshot
            # and a confirmed empty host have different meanings in the map.
            rows = self.snapshots.get(peer["id"])
            if rows is not None and not peer["changed"] and not state["mismatch"]:
                summary["devices"] = [
                    dict(id=d["id"], name=d["name"],
                         kind=d.get("kind") if d.get("kind") in ("3d", "cnc", "photo") else "generic",
                         online=bool(peer["connected"] and d.get("online") is True),
                         openFrame=d.get("openFrame") is True)
                    for d in rows
                ]
            if self.replication and not peer["changed"] and not state["mismatch"]:
                detail = self.details.get(peer["id"])
                if detail:
                    summary["detail"] = detail
                if peer["id"] in self.details:
                    summary["support"] = "available" if detail else (
                        "unsupported" if detail is None else "unavailable")
                summary["copy"] = self.replication.receipt(peer["id"])
            peers.append(summary)
        return dict(ready=state["ready"], enabled=state["enabled"],
                    mismatch=state["mismatch"], peers=peers)

    def change(self, data):
        if not isinstance(data, dict):
            raise HTTPException(400)
        if data == {"action": "enable"}:
            if self.key or not self.here or time.monotonic()-self.last >= MAX_AGE:
                raise HTTPException(409, "请检查 Tailscale 登录状态后刷新")
            key = X25519PrivateKey.generate()
            new = dict(secret=key.private_bytes_raw().hex(), links={},
                       host=identify(self.here, self.identity["nodeId"]))
        elif data == {"action": "disable"}:
            key, new = None, {}
        elif (set(data) == {"action", "id", "key", "node"} and self.key
              and isinstance(data["id"], str) and data["action"] in ("pair", "remove")):
            pk, key = data["id"], self.key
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
                                 owner=info["machine"].owner)
            new = self.state | dict(links=links)
        else:
            raise HTTPException(400, "无效的节点操作")
        try:
            self.persist(self.path, new)
        except OSError:
            raise HTTPException(503, "未能保存节点设置") from None
        self.key, self.state = key, new
        if not key:
            self.found.clear()
            self.snapshots.clear()
            self.details.clear()
            self.reachable.clear()
        elif data["action"] == "remove":
            self.forget(pk)
        self.next_search = 0
        self.wake.set()
        return self.status()

    def sign(self, pk, method, path, query="", filename="", body=b""):
        peer, link = self.visible[pk], self.links[pk]
        stamp = f"{int(time.time())}.{secrets.token_hex(16)}"
        digest = hashlib.sha256(body).hexdigest()
        tag = proof(self.key, link["key"], self.state["host"], identify(peer, link["node"]),
                    method, path, query, filename, stamp, digest)
        headers = self.headers(peer) | {"x-lab-stamp": stamp, "x-lab-tag": tag, "x-lab-digest": digest}
        if filename:
            headers["x-labtender-filename"] = filename
        if method == "POST":
            headers["content-type"] = "application/octet-stream" if path == UPLOAD else "application/json"
        return headers

    def verify(self, peer, req, path):
        if not peer or not self.trusted(peer.id) or not permitted(req.method, path):
            return False
        link = self.links[peer.id]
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
        expected = proof(self.key, link["key"], identify(peer, link["node"]), self.state["host"],
                         req.method, path, req.scope["query_string"].decode("latin1"),
                         req.headers.get("x-labtender-filename", ""), stamp, digest)
        if not hmac.compare_digest(tag, expected):
            return False
        self.seen = {k: t for k, t in self.seen.items() if t >= now}
        if tag in self.seen or len(self.seen) >= 8192:
            return False
        self.seen[tag] = now + 181
        return True

    async def incoming(self, scope, receive, send, dashboard, admin):
        req = Request(scope, receive)
        path = scope["path"][len(PREFIX):]
        if req.method == "GET" and path == "/hello":
            return await self.hello(req)(scope, receive, send)
        peer = self.incoming_peer(req)
        if not self.verify(peer, req, path):
            return await Response(status_code=403)(scope, receive, send)
        link = self.links[peer.id]

        def valid():
            return (self.trusted(peer.id) and self.links.get(peer.id) is link
                    and self.visible.get(peer.id) == peer)

        try:
            raw = await payload(req, path)
        except HTTPException as exc:
            return await Response(status_code=exc.status_code)(scope, receive, send)
        if not valid() or hashlib.sha256(raw).hexdigest() != req.headers["x-lab-digest"]:
            return await Response(status_code=403)(scope, receive, send)

        # Reconstruct only the allowlisted request. Never relay browser credentials,
        # proxy headers, arbitrary hosts, admin configuration or other links.
        headers = [(k, v) for k, v in scope["headers"] if k in
                   (b"host", b"content-type", b"accept", b"x-labtender-filename")]
        headers.append((b"content-length", str(len(raw)).encode()))
        inner = dict(scope, path=path, raw_path=path.encode(), headers=headers)
        inner[TUNNEL] = valid
        inner[CALLER] = peer.id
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
            await send(message)

        app = dashboard if path.startswith("/api/v1/") else admin
        await app(inner, replay, reply)

    def verified_reply(self, pk, headers, path, response):
        if not self.trusted(pk):
            return False
        peer, link = self.visible[pk], self.links[pk]
        tag = proof(self.key, link["key"], identify(peer, link["node"]), self.state["host"],
                    "REPLY", path, "", "", headers["x-lab-stamp"], headers["x-lab-tag"])
        return hmac.compare_digest(tag.encode(), response.headers.get("x-lab-reply", "").encode())

    async def file_request(self, pk, path, limit, *, body=None, filename="", query=""):
        """Read a bounded, signed reply or stage one 3MF. No printer commands or redirects."""
        method = "GET" if body is None else "POST"
        if (not self.connected(pk) or not permitted(method, path)
                or (body is not None and not 0 < len(body) <= {UPLOAD: LIMIT, LOCAL_STAGE: 1024}.get(path, 0))):
            raise HTTPException(503, "对方节点未连接")
        link, peer, here = self.links[pk], self.visible[pk], self.here

        def valid():
            return (self.trusted(pk) and self.links.get(pk) is link
                    and self.visible.get(pk) == peer and self.here == here)

        if body is not None and (not await self.pull(pk) or not valid()):
            raise HTTPException(503, "无法核对目标节点，未发送文件")
        url = httpx.URL(f"http://{peer.ip}:{PORT}{PREFIX}{path}", query=query.encode() or None)
        headers = self.sign(pk, method, path, url.query.decode(), filename, body or b"")
        timeout = 8 if path == "/api/v1/files" else 65
        try:
            async with asyncio.timeout(timeout), self.client(here, httpx.Timeout(timeout, connect=4)) as client:
                async with client.stream(method, url, headers=headers, content=body) as res:
                    if not valid() or not self.verified_reply(pk, headers, path, res):
                        raise HTTPException(502, "无法核实文件来源")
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
                    return bytes(buf)
        except (httpx.HTTPError, TimeoutError, OSError):
            raise HTTPException(502, "文件传输中断，请检查节点连接") from None

    async def template_catalog(self, node, key, parse):
        """Only accept an explicitly published library from this paired identity."""
        pk = next((k for k, v in self.links.items() if v["node"] == node and v["key"] == key), None)
        if not pk or not self.connected(pk):
            raise OSError("Paired host unavailable")
        link, peer, here = self.links[pk], self.visible[pk], self.here
        headers = self.sign(pk, "GET", TEMPLATES)
        url = f"http://{peer.ip}:{PORT}{PREFIX}{TEMPLATES}"
        async with self.client(here, 5) as client:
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

    async def pull(self, pk):
        if not self.trusted(pk):
            return
        link, here, peer = self.links[pk], self.here, self.visible[pk]
        try:
            headers = self.sign(pk, "GET", OVERVIEW)
            url = f"http://{peer.ip}:{PORT}{PREFIX}{OVERVIEW}"
            async with asyncio.timeout(5), self.client(here, 4) as client:
                async with client.stream("GET", url, headers=headers) as res:
                    if (res.status_code != 200 or res.headers.get("content-encoding")
                            or not self.verified_reply(pk, headers, OVERVIEW, res)):
                        if self.links.get(pk) is link and self.visible.get(pk) == peer:
                            self.reachable.pop(pk, None)
                            if res.status_code == 403:
                                # Explicit revocation is different from a link outage.
                                self.snapshots.pop(pk, None)
                                self.details.pop(pk, None)
                                if pk in self.found:
                                    self.found[pk]["accepts"] = False
                        return
                    buf = bytearray()
                    async for chunk in res.aiter_bytes():
                        if len(buf) + len(chunk) > 2 * 1024**2:
                            return
                        buf.extend(chunk)
            payload = json.loads(buf)
            rows = payload["devices"]
            details = None
            if "host" in payload:
                try:
                    details = peer_details.project(payload["host"], link["node"])
                except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
                    # Keep receiving device rows even if this host's optional
                    # resource data is corrupt or newer than our protocol.
                    details = False
            if not isinstance(rows, list) or len(rows) > 256:
                return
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
                self.reachable[pk] = time.monotonic()
                self.snapshots[pk] = rows
                self.details[pk] = details
                return True
        except (httpx.HTTPError, TimeoutError, OSError, KeyError, ValueError, TypeError, RecursionError):
            return

    def devices(self):
        result = []
        for pk, link in self.links.items():
            online = self.connected(pk)
            for row in self.snapshots.get(pk, []):
                # A remote ID is always scoped, including after a network outage.
                device = row | dict(id="@" + link["node"] + ":" + row["id"],
                                    name=row["name"] + " · " + link["name"],
                                    meshHost=link["name"], nativeName=row["name"],
                                    meshNode=link["node"], meshOnline=online)
                if not online:
                    device.update(online=False, state="OFFLINE", connection="offline",
                                  canReprint=False, printQueue=None, jobId=None, errors=[])
                result.append(device)
        return result

    async def run(self):
        # Slow discovery or a sleeping laptop must never hold up an active host.
        tasks = {}

        def schedule(key, fn, arg):
            if key not in tasks:
                work = asyncio.create_task(fn(arg))
                tasks[key] = work
                work.add_done_callback(lambda task: tasks.pop(key, None))

        try:
            while True:
                self.wake.clear()
                if self.available:
                    for pk in self.links:
                        schedule(("pull", pk), self.pull, pk)
                    now = time.monotonic()
                    if self.search_until > now and now >= self.next_search:
                        self.next_search = now + 6
                        peers = list(self.visible.values())
                        if peers:
                            self.offset %= len(peers)
                            window = (peers[self.offset:] + peers[:self.offset])[:MAX_PEERS]
                            self.offset = (self.offset + MAX_PEERS) % len(peers)
                            for peer in window:
                                schedule(("probe", peer.id), self.probe, peer)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), 2.5)
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def forward(self, node, path, req):
        if replica_path(path) or not permitted(req.method, path) or not NODE.fullmatch(node):
            raise HTTPException(404)
        pk = next((k for k, v in self.links.items() if v["node"] == node), None)
        if not pk or not self.connected(pk):
            raise HTTPException(503, "对方节点未连接")
        peer, link = self.visible[pk], self.links[pk]

        def valid():
            return (self.trusted(pk) and self.links[pk] is link and self.visible[pk] == peer)

        body = await payload(req, path)
        if req.method == "GET" and self.files and not req.scope["query_string"]:
            cached = await self.files.task_asset(pk, path)
            if not valid():
                raise HTTPException(403)
            if cached is not None:
                return cached
        if not valid():
            raise HTTPException(403)
        if req.method == "POST" and (not await self.pull(pk) or not valid()):
            raise HTTPException(503, "无法核对对方节点，操作未发送")
        url = httpx.URL(f"http://{peer.ip}:{PORT}{PREFIX}{path}", query=req.scope["query_string"] or None)
        query = url.query.decode("ascii")
        headers = self.sign(pk, req.method, path, query, req.headers.get("x-labtender-filename", ""), body)
        if path.endswith("/live"):
            headers["accept"] = "application/octet-stream"
        client = self.client(self.here, httpx.Timeout(95 if req.method == "POST" else 25, connect=4))
        try:
            request = client.build_request(req.method, url, headers=headers, content=body)
            res = await client.send(request, stream=True)
        except (httpx.HTTPError, OSError):
            await client.aclose()
            # Never retry a printer command on a network failure.
            raise HTTPException(502, "连接中断，请先核对设备和队列状态") from None

        if not valid() or not self.verified_reply(pk, headers, path, res):
            await res.aclose()
            await client.aclose()
            raise HTTPException(502, "未收到对方节点确认，请核对设备和队列状态")

        async def stream():
            try:
                async for chunk in res.aiter_raw():
                    if not valid():
                        return
                    yield chunk
            finally:
                await res.aclose()
                await client.aclose()

        mime = res.headers.get("content-type", "").split(";")[0]
        if mime not in ("application/json", "application/octet-stream", "image/png",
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
        @admin.get("/manage/mesh")
        async def directory():
            return self.status()

        @admin.post("/manage/mesh")
        async def edit(req: Request):
            if not self.path:
                raise HTTPException(403, "模拟模式不连接其他节点")
            return self.change(await settings_body(req))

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
    upload = path == UPLOAD
    if req.headers.get("content-type") != ("application/octet-stream" if upload else "application/json"):
        raise HTTPException(415)
    return await read_upload(req, LIMIT if upload else 65536)
