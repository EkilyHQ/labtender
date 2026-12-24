"""Content-addressed access to the studio library from a local manager."""
import asyncio
import hashlib
import io
import json
import math
import re
import sqlite3
import struct
import tempfile
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse
import time
import zipfile
import zlib
from dataclasses import dataclass
from urllib.parse import quote, unquote

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

import file_folders
import studio_folders
import view_cache
import jobs
import mesh
import model_mesh
import new_jobs
import reprint
from file_cache import FileCache, MAX_MIB, MIB, cache_path
from path_cache import VERSION

INDEX = "/api/v1/files"
PART_LIMITS = {"paths": 34 * MIB, "cover": 2 * MIB, "top": 2 * MIB, "download": jobs.LIMIT}
INVALID = (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError)
DOWNLOAD = re.compile(r"/manage/files/(queue|job)/([\w-]+)/([a-f0-9]+)/download")


def number(n, limit=2**63 - 1):
    return type(n) is int and 0 < n <= limit


def plates(use):
    return use["plates"] if use["kind"] == "staged" else [use["plate"]]


def geometry(item, indexes):
    flags = item.get("mesh", {})
    return {str(p): flags[str(p)] for p in indexes
            if isinstance(flags, dict) and str(p) in flags and type(flags[str(p)]) is bool}


def check_use(use, link):
    device = use["device"]
    if (not mesh.TOKEN.fullmatch(device) or not isinstance(use["printer"], str)
            or not isinstance(use["filename"], str) or not use["filename"].lower().endswith(".3mf")
            or (use.get("at") is not None and not math.isfinite(use["at"]))):
        raise ValueError
    if use["kind"] == "archive":
        if not number(use["record"]):
            raise ValueError
    elif use["kind"] == "queue":
        if not number(use["entry"]) or not (use["record"] is None or number(use["record"])):
            raise ValueError
    elif (use["kind"] != "staged" or use.get("downloadable") is not True
          or not isinstance(use["plates"], list) or not math.isfinite(use["expires"])):
        raise ValueError
    if not 1 <= len(plates(use)) <= 64 or not all(number(p, 9999) for p in plates(use)):
        raise ValueError
    # Expose only file references on the dashboard, never unsolicited node data.
    keep = ("kind", "filename", "task", "source", "original", "at", "plate", "plates", "record",
            "open", "entry", "position", "downloadable", "expires")
    if use["kind"] == "staged":
        keep += ("expiresIn",)
    return {k: use[k] for k in keep if k in use} | dict(
        device=f'@{link["node"]}:{device}',
        printer=use["printer"] + " · " + link["name"], nativePrinter=use["printer"])


def usable_reference(use, started):
    """Bound a temporary listing by time since the request began.

    Only the issuer's live, monotonic upload table can serve the actual file.
    A snapshot has no live request and cannot authorize even a listing.
    """
    if use["kind"] != "staged":
        return True
    if started is None:
        return False
    now = time.time()
    if "expiresIn" not in use:  # Older issuers only supply an absolute deadline.
        return 0 < use["expires"] - now <= new_jobs.TTL
    remaining = use.pop("expiresIn")
    elapsed = time.monotonic() - started
    if type(remaining) not in (int, float) or not 0 <= elapsed < remaining <= new_jobs.TTL:
        return False
    use["expires"] = now + (remaining - elapsed)
    return True


def addresses(sha, use):
    if use["kind"] == "staged":
        return f"/manage/files/staged/{sha}", f"/manage/files/staged/{sha}/download"
    if use["record"] is not None:
        base = f'/api/v1/print-history/{use["record"]}/archive'
        return base, base + "/download"
    device, entry = use["device"].split(":")[1], use["entry"]
    return f"/api/v1/devices/{device}/queue/{entry}", f"/manage/files/queue/{device}/{entry}/download"


@dataclass
class Source:
    pk: str
    link: dict
    item: dict
    use: dict
    base: str
    download: str

    def preview(self, plate):
        return f"{self.base}/{plate}" if self.use["kind"] == "staged" else self.base

    def metadata(self, plate, info=None):
        # Cache provenance, not stale queue positions, expiring handles or live task actions.
        by_plate = {}
        for use in [self.use, *self.item["uses"]]:
            for n in plates(use):
                if info and n != plate:
                    continue
                ref = {k: use[k] for k in ("device", "printer", "nativePrinter", "filename", "original", "source", "at") if k in use}
                by_plate.setdefault(n, dict(kind="cached", plate=n, **ref))
        slices = {str(n): self.item.get("slices", {}).get(str(n), {}) for n in by_plate}
        if info and info.get("slice"):
            slices[str(plate)] = info["slice"]
        return dict(size=self.item["size"], uses=list(by_plate.values()), slices=slices, info=info,
                    mesh=geometry(self.item, by_plate))


def valid_data(part, data, sha, size):
    if part == "download":
        return len(data) == size and data.startswith(b"PK\x03\x04") and hashlib.sha256(data).hexdigest() == sha
    if part == "paths":
        # Validate the gzip footer and cap decompression without retaining the expanded path.
        decoder = zlib.decompressobj(31)
        total = 0
        try:
            for i in range(0, len(data), 32768):
                block = data[i:i+32768]
                while block:
                    total += len(decoder.decompress(block, 256 * 1024))
                    if total > 40 * MIB:
                        return False
                    block = decoder.unconsumed_tail
            return decoder.eof and not decoder.unused_data
        except zlib.error:
            return False
    return (len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n")
            and all(0 < n <= 2048 for n in struct.unpack(">II", data[16:24])))


def response(part, data, name):
    if part == "download":
        return reprint.download(data, name)
    if part == "paths":
        return Response(data, media_type="text/plain", headers={"Content-Encoding": "gzip"})
    return Response(data, media_type="image/png", headers={"X-Content-Type-Options": "nosniff"})


def preview_bytes(raw, plate, part, history):
    try:
        obj = jobs.Archive(io.BytesIO(raw), "model.3mf", plate)
        if part == "info":
            return history.preview_info(obj)
        data = obj.paths() if part == "paths" else getattr(obj, part)
        if data:
            return data
    except (OSError, zipfile.BadZipFile, zlib.error, EOFError, *INVALID):
        pass
    raise HTTPException(404, "此打印盘没有可用预览")


class Library:
    def __init__(self, home, room, history, service):
        self.cache = FileCache(cache_path(home))
        self.room, self.history, self.service = room, history, service
        self.cache.authorized = self.authorized
        self.cache.replicas = self.replica_index
        self.filling = None
        self.offers = {}
        self.sources = {}
        self.names = {}
        self.projects = set()
        self.attachments = set()
        self.readers = asyncio.Semaphore(3)
        self.local_previews = asyncio.Semaphore(2)
        self.indexing = asyncio.Lock()
        self.geometry = None
        self.mesh_lock = asyncio.Lock()
        self.mesh_reader = asyncio.Lock()
        self.pending = {}
        self.scanner = None
        self.directory_checks = {}
        self.locks = [asyncio.Lock() for _ in range(128)]

    async def close(self):
        self.pending.clear()
        self.offers.clear()
        if self.filling:
            self.filling.cancel()
            await asyncio.gather(self.filling, return_exceptions=True)
        if self.scanner:
            await self.scanner

    def saved(self, info):
        # The upload response promises immediate local access, even before
        # the next directory refresh or the next periodic backup scan.
        sha = info["sha256"]
        self.names[sha] = info["filename"]
        if info.get("attachment"):
            self.attachments.add(sha)
        if info["project"]:
            self.projects.add(sha)
        if replicas := getattr(self.room, "replication", None):
            replicas.invalidate()

    def replica_index(self):
        replicas = getattr(self.room, "replication", None)
        return replicas.store.index() if replicas else {}

    def authorized(self, pairing):
        if not (isinstance(pairing, list) and len(pairing) == 2 and isinstance(pairing[0], str)):
            return False
        key = self.room.views.key(pairing[0])
        return bool(key and hashlib.sha256(key).hexdigest() == pairing[1])

    def offer(self, pk, link, offered):
        # Keep only the newest live offer per member. Serialize large reads
        # without letting the first peer to answer starve slower owners.
        self.offers[pk] = (link, offered)
        if not self.filling or self.filling.done():
            self.filling = asyncio.create_task(self.drain_offers())

    async def drain_offers(self):
        while self.offers:
            pk = next(iter(self.offers))
            link, offered = self.offers.pop(pk)
            if self.room.links.get(pk) is link:
                await self.fill_folders(pk, link, offered)

    async def fill_folders(self, pk, link, offered):
        """Fill an existing folder from its owner even behind a studio relay.

        This is a bounded read cache, not a recovery point. Do not evict
        foreground reads, follow a snapshot, fetch temporary jobs, or
        redistribute another member's backup.
        """
        key = self.room.views.key(pk)
        if not key or not isinstance(offered, list):
            return
        pairing = [pk, hashlib.sha256(key).hexdigest()]

        def live():
            if self.room.links.get(pk) is not link or not self.authorized(pairing):
                return False
            route = self.room.replica_target(pk)
            if not route:
                return False
            hop = pk if route == pk else self.room.studio.gateway(route)
            return bool(hop and not self.room.congested(hop))

        try:
            wanted = await asyncio.to_thread(file_folders.missing_originals, self.history)
            if not wanted or not live():
                return
            if replica := getattr(self.room, "replication", None):
                wanted.difference_update(replica.store.index())
            stats, index = await asyncio.to_thread(self.cache.index)
            if not stats:
                return
            wanted.difference_update(k for k, _, part, _ in index if part == "download")
            budget = stats["limitMiB"]*MIB - stats["used"]
            count = 0
            for row in offered:
                if not wanted or not live() or count >= 8:
                    break
                if not isinstance(row, list) or len(row) != 3:
                    continue
                sha, name, size = row
                if not (isinstance(sha, str) and mesh.KEY.fullmatch(sha) and sha in wanted
                        and number(size, min(jobs.LIMIT, budget)) and isinstance(name, str)
                        and name.lower().endswith(".3mf") and len(name) <= 255):
                    continue
                count += 1
                wanted.remove(sha)
                async with self.locks[int(sha[:4], 16) % len(self.locks)]:
                    if not live():
                        break
                    try:
                        raw = await self.room.file_request(pk, f"/manage/files/filed/{sha}/download", size)
                        if not live() or not await asyncio.to_thread(valid_data, "download", raw, sha, size):
                            continue
                        info = await asyncio.to_thread(new_jobs.inspect_library, raw, quote(name))
                        if (info["sha256"] != sha or info["project"] or not info["plates"]
                                or sha not in await asyncio.to_thread(file_folders.missing_originals, self.history)
                                or not live()):
                            continue
                        uses = [dict(kind="cached", device=f'@{link["node"]}:project', plate=n,
                                     filename=name, printer=info["model"]) for n in info["plates"]]
                        meta = dict(size=size, uses=uses, slices={}, pairing=pairing)
                        if await asyncio.to_thread(self.cache.put, sha, 0, "download", meta, raw, background=True):
                            budget -= size
                    except HTTPException:
                        continue
                await asyncio.sleep(.1)
        except (OSError, sqlite3.Error, *INVALID):
            # A later live directory exchange retries the remaining entries.
            return

    def catalog_access(self, sha, expected=None):
        c = getattr(self.room, "center", None)
        if not c or not c.ready():
            if expected:
                raise HTTPException(404, "工作室访问权限已变化")
            return
        if sha in c.state.directory.retired:
            raise HTTPException(404, "文件已从工作室移除")
        record = c.catalog.files().get(sha)
        if expected and (c.channel is not expected[0] or
                         expected[1] and (not record or not c.content.visible(record))):
            raise HTTPException(404, "工作室访问权限已变化")
        return c.channel, bool(record and record.get("scope") == "borrowed")

    async def local_model(self, sha):
        scope = self.catalog_access(sha)
        if scope:
            catalog = self.room.center.catalog
            if catalog.asset(sha):
                try:
                    return await self.room.center.content.read(sha)
                except (ValueError, OSError):
                    pass
        raw = await asyncio.to_thread(self.history.original, sha)
        if raw is not None:
            return raw
        staged = self.staged(sha)
        if staged:
            return staged[0]
        cached = await asyncio.to_thread(self.cache.get, sha, 0, "download", touch=False)
        if cached:
            return cached[1]
        replicas = getattr(self.room, "replication", None)
        if replicas:
            saved = await asyncio.to_thread(replicas.store.original, sha)
            if saved:
                return saved[0]

    async def remember(self, sha, data, indexes):
        async with self.mesh_reader:
            if await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest()) != sha:
                raise ValueError("文件校验失败")
            flags = await asyncio.to_thread(model_mesh.summary, data, indexes)
            async with self.mesh_lock:
                if self.geometry is None:
                    self.geometry = await asyncio.to_thread(self.cache.mesh_index)
                combined = self.geometry.get(sha, {}) | flags
                self.geometry[sha] = combined
                await asyncio.to_thread(self.cache.remember_mesh, sha, combined)
        return flags

    async def scan(self):
        # Keep in-flight entries in pending. Concurrent browsers coalesce by SHA.
        while self.pending:
            sha = next(iter(self.pending))
            indexes = self.pending[sha].copy()
            try:
                data = await self.local_model(sha)
                if not data:
                    raise ValueError
                await self.remember(sha, data, indexes)
            except (OSError, sqlite3.Error, *INVALID):
                # Don't make the dashboards poll forever on a corrupt or expired
                # source. A manual check can retry it; failures aren't persisted.
                self.geometry.setdefault(sha, {}).update(dict.fromkeys(map(str, indexes)))
            finally:
                data = None
                more = self.pending.pop(sha, set()) - indexes
                if more:
                    self.pending[sha] = more
            await asyncio.sleep(0)

    async def annotate(self, items):
        """Answer hot lookups immediately, bound cold-list latency on a Pi."""
        async with self.mesh_lock:
            if self.geometry is None:
                self.geometry = await asyncio.to_thread(self.cache.mesh_index)
            requests = []
            for item in items:
                if item.get("project") or item.get("attachment") or (item.get("snapshotOnly") and not item.get("cachedOriginal")):
                    continue
                sha = item["sha256"]
                indexes = {n for u in item["uses"] for n in plates(u)}
                known = self.geometry.get(sha, {})
                if not isinstance(known, dict):
                    self.geometry.pop(sha)
                    known = {}
                local = item.get("cachedOriginal") or any(
                    not u["device"].startswith("@") and u["kind"] != "cached" for u in item["uses"])
                missing = {p for p in indexes if str(p) not in known}
                if local and missing:
                    self.pending.setdefault(sha, set()).update(missing)
                requests.append((item, indexes, local))
            if self.pending and (not self.scanner or self.scanner.done()):
                self.scanner = asyncio.create_task(self.scan())
        if self.scanner and not self.scanner.done():
            await asyncio.wait([self.scanner], timeout=0.08)
        for item, indexes, local in requests:
            known = self.geometry.get(item["sha256"], {})
            item["mesh"] = geometry(item, indexes) | geometry({"mesh": known}, indexes)
            if local and any(str(p) not in known for p in indexes):
                item["meshPending"] = True
            elif local or all(str(p) in item["mesh"] for p in indexes):
                item.pop("meshPending", None)

    def verified_copies(self):
        from replication import identity
        store = self.room.replication.store
        digests = set()
        for pk, link in self.room.links.items():
            if not self.room.can_snapshot(pk):
                continue
            key = identity(link)
            receipt = store.copies.get(key, {})
            if receipt.get("recoverable") and not receipt.get("damaged"):
                digests.update(item["sha256"] for item in store.library.get(key, ()))
        return sorted(digests)

    def backup_summary(self, files, inventories):
        def site(info):
            name = str((info or {}).get("locationName") or "").strip().casefold()
            return name if name != "本地工作室" else ""
        here = site(getattr(self.room, "identity", {}))
        hosts, pending, seen = [], 0, set()
        for pk, link in self.room.links.items():
            node = link["node"]
            if node in seen:
                continue
            seen.add(node)
            details = getattr(self.room, "details", {}).get(pk)
            there = site(details)
            if here and here == there:
                continue
            inventory = inventories.get(pk)
            if not here or not there or inventory is None or not self.room.connected(pk):
                pending += 1
                continue
            hosts.append((details["locationName"] + " · " + (link.get("name") or node[:8]), inventory))
        for sha, item in files.items():
            item["backup"] = dict(hosts=[label for label, keys in hosts if sha in keys], pending=pending)

    @staticmethod
    def _replica_kind(saved):
        if saved.get("attachment"):
            return dict(attachment=True)
        if saved.get("project"):
            return dict(project=True, mesh={str(u["plate"]): True for u in saved["uses"]})
        return {}

    @staticmethod
    def decode_catalog(raw, link):
        data = json.loads(raw)
        if data["nodeId"] != link["node"] or not isinstance(data["items"], list):
            raise ValueError
        items = []
        for item in data["items"]:
            if (not mesh.KEY.fullmatch(item["sha256"]) or not number(item["size"], jobs.LIMIT)
                    or not item["uses"] or not isinstance(item.get("slices", {}), dict)):
                raise ValueError
            uses = [check_use(u, link) for u in item["uses"]]
            items.append(dict(sha256=item["sha256"], size=item["size"], uses=uses,
                              slices=item.get("slices", {}), meshPending=item.get("meshPending") is True,
                              mesh=geometry(item, {p for use in uses for p in plates(use)})))
        keys = data.get("verifiedCopies")
        valid = isinstance(keys, list) and all(isinstance(k, str) and mesh.KEY.fullmatch(k) for k in keys)
        return (items, bool(data.get("error") or data.get("partial")), set(keys) if valid else None,
                data.get("studioPins"), data.get("filedSlices"))

    async def catalog(self, pk, link, mode):
        async def receive(previous):
            raw = (await self.room.file_request(pk, INDEX, 12*MIB, compact=True, previous=previous)
                   if mode else await self.room.file_request(pk, INDEX, 12*MIB))
            items, failed, copies, pins, _ = await asyncio.to_thread(self.decode_catalog, raw, link)
            if failed and mode:
                raise ValueError("Incomplete file index")
            if pins and self.room.links.get(pk) is link and self.room.connected(pk):
                await asyncio.to_thread(file_folders.merge_pins, self.history, pins)
            return raw if mode else (items, failed, copies, None)
        try:
            if not mode:
                return await receive(None)
            view = await self.room.views.read(pk, "files", receive, 24, mode)
            if not view.record:
                return [], True, None, view
            items, _, copies, _, offered = await asyncio.to_thread(self.decode_catalog, view.record.data, link)
            if mode == "sync" and not view.stale and view.record.live:
                if offered:
                    self.offer(pk, link, offered)
                else:
                    self.offers.pop(pk, None)
            return items, False, copies, view
        except (HTTPException, *INVALID):
            return [], True, None, None

    async def merged(self, local, *, mode=None, sync=None):
        # Don't hold the index lock across network requests. Only the browser
        # can opt into the read model. Matching, staging and MCP require live data.
        peers = [(pk, link) for pk, link in self.room.links.items()
                 if self.room.connected(pk) or (mode and self.room.can_snapshot(pk))]
        started = time.monotonic()
        results = await asyncio.gather(*(self.catalog(pk, link, mode) for pk, link in peers))
        async with self.indexing:
            stats, cached = await asyncio.to_thread(self.cache.index)
            files = {f["sha256"]: f for f in local}
            names = {sha: item["uses"][0]["filename"] for sha, item in files.items()}
            sources, partial = {}, False
            inventories = {}
            snapshots, views = [], []
            for (pk, link), (items, failed, copies, view) in zip(peers, results):
                if self.room.links.get(pk) is not link:
                    continue
                online = self.room.replica_target(pk) is not None if mode else self.room.connected(pk)
                if view and self.room.can_snapshot(pk):
                    views.append(view)
                    if view.stale or not online:
                        partial = True
                        if view.record:
                            snapshots.append((pk, link, items, view.record.stamp))
                        continue
                if not online or (mode and not self.room.can_snapshot(pk)):
                    continue
                partial |= failed
                if not failed:
                    inventories[pk] = copies
                origin = started if not view else (view.record.seen if view.record and view.record.live else None)
                for item in items:
                    # Even a recently fetched staging handle may have expired.
                    item["uses"] = [u for u in item["uses"] if usable_reference(u, origin)]
                    if not item["uses"]:
                        continue
                    sha = item["sha256"]
                    current = files.setdefault(sha, dict(sha256=sha, size=item["size"], uses=[]))
                    if current["size"] != item["size"]:
                        partial = True
                        continue
                    current["uses"].extend(item["uses"])
                    current.setdefault("mesh", {}).update(item["mesh"])
                    if item["meshPending"]:
                        current["meshPending"] = True
                    current["slices"] = item["slices"] | current.get("slices", {})
                    for u in item["uses"]:
                        src = Source(pk, link, item, u, *addresses(sha, u))
                        sources.setdefault(sha, []).append(src)
            if sync is not None:
                sync.update(view_cache.summary(views))
            # Never turn a snapshot into a routing source, a queue position,
            # a backup receipt, a pending analysis or a live upload handle.
            for pk, link, items, stamp in snapshots:
                for item in items:
                    sha = item["sha256"]
                    if sha in files:
                        continue
                    item["uses"] = [u for u in item["uses"] if usable_reference(u, None)]
                    if item["uses"]:
                        source = Source(pk, link, item, item["uses"][0], "", "")
                        meta = source.metadata(None)
                        files[sha] = dict(meta, sha256=sha, snapshotOnly=True, snapshotAt=int(stamp))
            self.sources, self.names = sources, names
            self.attachments = {f["sha256"] for f in local if f.get("attachment")}
            self.projects = {item["sha256"] for item in local if item.get("project")}
            for sha, plate, part, meta in cached:
                if (not number(meta.get("size"), jobs.LIMIT) or not isinstance(meta.get("slices"), dict)
                        or not isinstance(meta.get("uses"), list) or not meta["uses"]
                        or not all(isinstance(u, dict) and u.get("kind") == "cached"
                                   and number(u.get("plate"), 9999) and isinstance(u.get("filename"), str)
                                   and isinstance(u.get("device"), str) and isinstance(u.get("printer"), str)
                                   for u in meta["uses"])):
                    continue
                current = files.setdefault(sha, dict(sha256=sha, size=meta["size"], uses=[]))
                current["slices"] = meta["slices"] | current.get("slices", {})
                flags = geometry(meta, [u["plate"] for u in meta["uses"]])
                current["mesh"] = flags | current.get("mesh", {})
                present = {p for u in current["uses"] for p in plates(u)}
                current["uses"].extend(u for u in meta["uses"] if u["plate"] not in present)
                if part == "download":
                    current["cachedOriginal"] = True
                else:
                    current.setdefault("cachedParts", {}).setdefault(plate, []).append(part)
            replicas = getattr(self.room, "replication", None)
            if replicas:
                # Capture pending entries before refresh can promote them.
                pending = list(replicas.store.pending_index()) if mode else ()
                for sha, saved in replicas.store.index().items():
                    current = files.setdefault(sha, dict(sha256=sha, size=saved["size"], uses=[]))
                    # An offline replica can describe its own contents, never
                    # replace a local or live definition, or act as its source.
                    if sha not in names and sha not in sources:
                        current.update(self._replica_kind(saved))
                        if current.get("attachment"):
                            self.attachments.add(sha)
                        if current.get("project"):
                            self.projects.add(sha)
                    current["durable"] = current["cachedOriginal"] = True
                    present = {p for u in current["uses"] for p in plates(u)}
                    current["uses"].extend(dict(u) for u in saved["uses"] if u["plate"] not in present)
                # Pending rows must never enter staging, asset lookup or receipts.
                # A live source or an independently cached original takes precedence.
                if mode:
                    for saved, stamp in pending:
                        digest = saved["sha256"]
                        if digest not in files:
                            files[digest] = dict(sha256=digest, size=saved["size"],
                                                 uses=[dict(u) for u in saved["uses"]],
                                                 snapshotOnly=True, snapshotAt=int(stamp),
                                                 **self._replica_kind(saved))
                            partial = True
            if (center := getattr(self.room, "center", None)) and center.ready():
                files = {f["sha256"]: f for f in center.catalog.library(list(files.values()))}
                self.attachments.update(k for k, f in files.items() if f.get("attachment"))
                self.projects.update(k for k, f in files.items() if f.get("project"))
            self.backup_summary(files, inventories)
            ordered = sorted(files.values(), key=lambda f: f["uses"][0].get("at") or 0, reverse=True)
            return ordered, stats, partial

    def connected(self, src):
        return self.room.links.get(src.pk) is src.link and self.room.replica_target(src.pk) is not None

    def read_order(self, candidates):
        """Rank eligible sources, never invent a route from a directory snapshot."""
        def priority(src):
            peer = self.room.visible.get(src.pk)
            rank = (0 if peer and peer.direct and peer.direct.source else 1) if self.room.connected(src.pk) else 2
            delay = self.room.quality.get(src.pk, {}).get("delay", 0)
            return self.room.congested(src.pk), rank, delay, src.use["kind"] != "archive"

        # Large libraries frequently have dozens of task references to the
        # same bytes. Try one per host before another URL on a failing host.
        seen, first, later = set(), [], []
        for src in sorted(candidates, key=priority):
            (later if src.pk in seen else first).append(src)
            seen.add(src.pk)
        return first + later

    async def info(self, pk, base, *, original=False):
        try:
            data = json.loads(await self.room.file_request(pk, base, MIB))
            if (not mesh.KEY.fullmatch(data["sha256"]) or not number(data["plate"], 9999)
                    or not number(data["size"], jobs.LIMIT) or not isinstance(data["filename"], str)
                    or (not original and data.get("pathVersion") != VERSION)):
                raise ValueError
            keys = ("filename", "plate", "sha256", "pathVersion", "size", "cover", "top", "paths",
                    "grams", "seconds", "filaments", "slice", "pauseLayers", "bedType", "bedBounds",
                    "printerModel")
            return {k: data[k] for k in keys if k in data}
        except INVALID:
            raise HTTPException(502, "对方节点的预览信息无效或版本不匹配") from None

    async def task_asset(self, pk, path):
        """Also populate the same cache from remote current, queued and history dialogs."""
        match = mesh.TASK_ASSET.fullmatch(path)
        download = DOWNLOAD.fullmatch(path)
        if match:
            base, part = match.groups()
        elif download:
            kind, device, number_id = download.groups()
            base, part = f"/api/v1/devices/{device}/{kind}/{number_id}", "download"
        else:
            return None
        link = self.room.links[pk]
        try:
            info = await self.info(pk, base, original=part == "download")
        except HTTPException as exc:
            if exc.status_code == 404 and download:
                # Older nodes may provide only the validated queue attachment.
                return None
            raise
        if not part or part == "info":
            return JSONResponse(info)
        sha, plate = info["sha256"], info["plate"]
        device = base.split("/")[4] if "/devices/" in base else "archive"
        use = dict(kind="cached", device=f'@{link["node"]}:{device}', printer=link["name"],
                   plate=plate, filename=info["filename"], at=None)
        item = dict(size=info["size"], uses=[use], slices={str(plate): info.get("slice", {})})
        src = Source(pk, link, item, use, base, path)
        return await self.asset(sha, plate, part, src, info)

    def staged(self, sha, plate=None):
        for doc, expires in self.service.uploads.items.values():
            if (doc.sha256 == sha and doc.plates and not doc.media and doc.upload_info
                    and expires > time.monotonic() and doc.printer in self.service.printers
                    and (plate is None or plate in doc.plates)):
                return doc.data, doc.upload_info["original"]

    async def local(self, sha, *, owned=False):
        # A paired node can only ask us to stage one of our own originals.
        # Never forward such requests or serve them from the disposable cache.
        self.catalog_access(sha)
        if owned or sha in self.names:
            data = await asyncio.to_thread(self.history.original, sha)
            if data:
                return data, self.names.get(sha, f"model-{sha[:8]}.gcode.3mf")
        if not owned and (center := getattr(self.room, "center", None)) and center.ready():
            if name := center.catalog.asset(sha):
                try:
                    return await center.content.read(sha), name
                except (ValueError, OSError):
                    pass
        return self.staged(sha)

    async def asset(self, sha, plate, part, direct=None, info=None):
        scope = self.catalog_access(sha)
        result = await self._asset(sha, plate, part, direct, info)
        self.catalog_access(sha, scope)
        return result

    async def _asset(self, sha, plate, part, direct=None, info=None):
        if not mesh.KEY.fullmatch(sha) or not number(plate, 9999) or part not in {*PART_LIMITS, "info"}:
            raise HTTPException(404)
        # Serialize misses for the same content, including simultaneous downloads of different plates.
        # Cache hits do not queue behind unrelated slow peer downloads.
        async with self.locks[int(sha[:4], 16) % len(self.locks)]:
            candidates = [direct] if direct else self.sources.get(sha, [])
            peers = [s for s in candidates if self.connected(s)
                     and (part == "download" or plate in plates(s.use))]
            local = await self.local(sha)
            if not local and part != "info":
                hit = await asyncio.to_thread(self.cache.get, sha, plate, part)
                if hit:
                    meta, data = hit
                    return response(part, data, meta["uses"][0]["filename"])
            if not local and part == "info":
                saved, parts = await asyncio.to_thread(self.cache.preview, sha, plate)
                if saved and peers:
                    return JSONResponse(saved)
            raw_meta = None
            if not local and part != "download":
                raw = await asyncio.to_thread(self.cache.get, sha, plate, "download")
                if raw:
                    raw_meta = raw[0]
                    local = (raw[1], raw_meta["uses"][0]["filename"])
            replicas = getattr(self.room, "replication", None)
            if not local and replicas:
                # Prefer already parsed previews, then the durable original. As
                # with a cached original this cannot serve a third host's request.
                saved_item = replicas.store.index().get(sha)
                if saved_item:
                    local = await asyncio.to_thread(replicas.store.original, sha)
                    if local:
                        raw_meta = dict(saved_item, slices={})
            if local:
                raw, name = local
                attachment = sha in self.attachments or bool(raw_meta and raw_meta.get("attachment"))
                if part == "download":
                    return reprint.download(raw, name, attachment=attachment)
                if attachment:
                    raise HTTPException(404)
                async with self.local_previews:
                    if sha in self.projects and part == "cover" and raw.startswith(b"PK"):
                        def cover():
                            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                                return jobs.png(z, f"Metadata/plate_{plate}.png") or jobs.png(z, f"Metadata/plate_no_light_{plate}.png")
                        try:
                            image = await asyncio.to_thread(cover)
                            if image:
                                return response(part, image, name)
                        except (OSError, zipfile.BadZipFile, zlib.error, EOFError, *INVALID):
                            pass
                    value = await asyncio.to_thread(preview_bytes, raw, plate, part, self.history)
                    if part == "info":
                        return JSONResponse(value | dict(filename=name))
                    if raw_meta:
                        # A cached 3MF can rebuild its own previews after a parser
                        # upgrade or partial eviction. Keep these under the same LRU.
                        details = await asyncio.to_thread(preview_bytes, raw, plate, "info", self.history)
                        meta = dict(raw_meta, info=details | dict(filename=name))
                        meta["uses"] = [u for u in meta["uses"] if u["plate"] == plate]
                        if meta["uses"]:
                            await asyncio.to_thread(self.cache.put, sha, plate, part, meta, value)
                    return response(part, value, name)
            if part == "info" and saved:
                return JSONResponse(saved | dict(paths="paths" in parts, cover="cover" in parts,
                                                 top="top" in parts, cachedOnly=True))
            async with self.readers:
                failure = HTTPException(404, "来源未连接，本机没有所需内容")
                for src in self.read_order(peers):
                    try:
                        if part != "download":
                            details = info or await self.info(src.pk, src.preview(plate))
                            if (details["sha256"], details["plate"], details["size"]) != (sha, plate, src.item["size"]):
                                raise HTTPException(409, "来源文件已变化，请刷新")
                            if part == "info":
                                return JSONResponse(details)
                        else:
                            details = None
                        path = src.download if part == "download" else src.preview(plate) + "/" + part
                        if not self.connected(src):
                            continue
                        data = await self.room.file_request(src.pk, path, PART_LIMITS[part])
                        if not await asyncio.to_thread(valid_data, part, data, sha, src.item["size"]):
                            raise HTTPException(502, "文件校验失败")
                        if not self.connected(src):
                            continue
                        await asyncio.to_thread(self.cache.put, sha, plate, part, src.metadata(plate, details), data)
                        return response(part, data, src.use.get("original") or src.use["filename"])
                    except HTTPException as exc:
                        failure = exc
                raise failure

    async def bundle(self, files):
        if not isinstance(files, list) or not 1 <= len(files) <= 100:
            raise HTTPException(400, "请一次选择 1 至 100 个原件")
        work = tempfile.SpooledTemporaryFile(max_size=4 * MIB)
        try:
            used, keys, names, scopes = 0, set(), set(), {}
            with zipfile.ZipFile(work, "w") as archive:
                for row in files:
                    if (not isinstance(row, dict) or row.keys() != {"sha256","plate","name"}
                            or not isinstance(row["name"], str) or not isinstance(row["sha256"], str)
                            or row["sha256"] in keys):
                        raise HTTPException(400, "下载参数有误")
                    key = row["sha256"]
                    scopes[key] = self.catalog_access(key)
                    original = await self.asset(key, row["plate"], "download")
                    raw = original.body
                    if hashlib.sha256(raw).hexdigest() != key:
                        raise HTTPException(409, "文件校验失败")
                    keys.add(key)
                    used += len(raw)
                    if used > 128 * MIB:
                        raise HTTPException(413, "单次下载上限 128 MiB，请分批下载")
                    name = re.sub(r'[^\w .()+-]', "_", row["name"])[:100].strip(". ") or key[:12]
                    # Use the validated download, including when the only
                    # remaining copy is a replica. self.names is local-only.
                    original_name = unquote(original.headers["content-disposition"].split("''")[-1])
                    _, dot, ext = original_name.rpartition(".")
                    suffix = "." + ext.lower() if dot and re.fullmatch(r"[A-Za-z0-9]{1,15}", ext) else ""
                    if not name.lower().endswith(suffix.lower()):
                        name += suffix
                    if re.match(r"(?i)^(?:aux|prn|nul|con|com[0-9]|lpt[0-9])(?:[. ]|$)", name):
                        name = "_" + name
                    base = name
                    n = 1
                    while name.casefold() in names:
                        n += 1
                        name = f"{n}-{key[:12]}-" + base
                    names.add(name.casefold())
                    await asyncio.to_thread(archive.writestr, name, raw)
            for key, scope in scopes.items():
                self.catalog_access(key, scope)
            work.seek(0)
            return StreamingResponse(iter(lambda: work.read(65536), b""), media_type="application/zip",
                                     headers={"Content-Disposition": 'attachment; filename="Labtender.zip"'},
                                     background=BackgroundTask(work.close))
        except BaseException:
            work.close()
            raise

    async def pull_folders(self, pk):
        link = self.room.links.get(pk)
        if not link or time.monotonic() < self.directory_checks.get(pk, 0):
            return
        self.directory_checks[pk] = time.monotonic() + 20
        try:
            data = json.loads(await self.room.file_request(pk, studio_folders.PATH, 8*MIB))
            if self.room.links.get(pk) is link and self.room.connected(pk):
                await asyncio.to_thread(studio_folders.exchange, self.history, data)
        except (HTTPException, sqlite3.Error, ValueError, TypeError, OSError, KeyError, RecursionError):
            self.directory_checks[pk] = time.monotonic() + 10

    def install(self, admin):
        @admin.get("/manage/files/filed/{sha}/download")
        async def filed_slice(req: Request, sha: str):
            if (req.scope.get("labtender.mcp") or mesh.CALLER not in req.scope
                    or not req.scope.get(mesh.TUNNEL, lambda: False)()):
                raise HTTPException(403)
            if not mesh.KEY.fullmatch(sha):
                raise HTTPException(404)
            self.catalog_access(sha)
            rows = await asyncio.to_thread(file_folders.filed_slices, self.history, sha)
            if not rows:
                raise HTTPException(404)
            raw = await asyncio.to_thread(self.history.original, sha)
            if (not raw or not req.scope[mesh.TUNNEL]()
                    or rows != await asyncio.to_thread(file_folders.filed_slices, self.history, sha)):
                raise HTTPException(404)
            return reprint.download(raw, rows[0][1])

        @admin.get(studio_folders.PATH)
        async def directories(req: Request):
            if (req.scope.get("labtender.mcp") or mesh.CALLER not in req.scope
                    or not req.scope.get(mesh.TUNNEL, lambda: False)()):
                raise HTTPException(403)
            return await asyncio.to_thread(studio_folders.exchange, self.history)

        @admin.post("/manage/files/bundle")
        async def download_selection(req: Request):
            if req.scope.get("labtender.mcp"):
                raise HTTPException(403)
            body = await mesh.settings_body(req, limit=100 * 1024)
            if body.keys() != {"files"}:
                raise HTTPException(400)
            return await self.bundle(body["files"])

        @admin.post("/manage/files/library/{sha}/{plate}/mesh")
        async def inspect_mesh(sha: str, plate: int, req: Request):
            # Explicit action for a legacy peer that did not publish geometry flags.
            if req.scope.get("labtender.mcp"):
                raise HTTPException(403)
            if await mesh.settings_body(req, limit=64):
                raise HTTPException(400)
            doc = await self.asset(sha, plate, "download")
            try:
                flags = await self.remember(sha, doc.body, [plate])
            except ValueError:
                raise HTTPException(409, "文件校验失败") from None
            if flags[str(plate)] is None:
                raise HTTPException(422, "无法确认此盘的模型网格")
            return {"hasMesh": flags[str(plate)]}

        @admin.get("/manage/files/library/{sha}/{plate}")
        @admin.get("/manage/files/library/{sha}/{plate}/{part}")
        async def library_asset(sha: str, plate: int, req: Request, part: str = "info"):
            if mesh.TUNNEL in req.scope:
                source = await self.local(sha, owned=True)
                if not source or part != "download":
                    raise HTTPException(404)
                return reprint.download(*source)
            return await self.asset(sha, plate, part)

        @admin.get("/manage/files/staged/{sha}/{plate}")
        @admin.get("/manage/files/staged/{sha}/{plate}/{part}")
        async def staged_asset(sha: str, plate: int, part: str = "info"):
            if not mesh.KEY.fullmatch(sha) or part not in {"info", "cover", "top", "paths"}:
                raise HTTPException(404)
            async with self.readers:
                local = self.staged(sha, plate)
                if not local:
                    raise HTTPException(404, "暂存文件已失效")
                raw, name = local
                data = await asyncio.to_thread(preview_bytes, raw, plate, part, self.history)
                if part == "info":
                    return JSONResponse(data | dict(filename=name))
                return response(part, data, name)

        @admin.post("/manage/files/cache")
        async def configure(req: Request):
            data = await mesh.settings_body(req)
            if set(data) != {"limitMiB"} or not number(data["limitMiB"], MAX_MIB):
                raise HTTPException(400, f"容量应为 1 至 {MAX_MIB} MiB")
            try:
                return await asyncio.to_thread(self.cache.resize, data["limitMiB"])
            except (OSError, sqlite3.Error):
                raise HTTPException(503, "本机缓存设置保存失败") from None

        @admin.post(mesh.LOCAL_STAGE)
        @admin.post("/manage/files/stage")
        async def stage(req: Request):
            own = req.scope["path"] == mesh.LOCAL_STAGE
            data = await mesh.settings_body(req)
            keys = {"sha256", "plate", "device"}
            if (set(data) != (keys if own else keys | {"node"})
                    or not isinstance(data["device"], str) or not mesh.TOKEN.fullmatch(data["device"])
                    or not isinstance(data["sha256"], str) or not mesh.KEY.fullmatch(data["sha256"])
                    or not number(data["plate"], 9999)
                    or not isinstance(data.get("node", ""), str)
                    or (data.get("node") and not mesh.NODE.fullmatch(data["node"]))):
                raise HTTPException(400, "请选择文件和目标设备")
            node = data.pop("node", "")
            device, sha, plate = data["device"], data["sha256"], data["plate"]
            self.catalog_access(sha)
            if sha in self.attachments:
                raise HTTPException(400, "普通文件不能用于打印")
            if own:
                printer = self.service.check_device(device)
                local = await self.local(sha, owned=True)
                if not local:
                    raise HTTPException(404, "本机没有原件")
                async with self.service.readers:
                    return await self.service.stage_slice(printer, local[0], quote(local[1], safe=""), plate=plate)
            if node:
                pk = next((k for k, v in self.room.links.items() if v["node"] == node), None)
                if pk and self.room.connected(pk):
                    link = self.room.links[pk]
                elif (member := self.room.members().get(node)) and member.online:
                    pk, link = member.route, None
                else:
                    raise HTTPException(503, "目标节点离线")
                if link and any(src.link is link for src in self.sources.get(sha, [])):
                    try:
                        raw = await self.room.file_request(pk, mesh.LOCAL_STAGE, 8192,
                                                           body=json.dumps(data).encode())
                    except HTTPException as exc:
                        if exc.status_code != 404:
                            raise
                    else:
                        return receipt(raw, sha, plate)
            else:
                printer = self.service.check_device(device)
            doc = await self.asset(sha, plate, "download")
            filename = doc.headers["content-disposition"].split("''")[-1]
            if not node:
                async with self.service.readers:
                    return await self.service.stage_slice(printer, doc.body, filename, plate=plate)
            if ((link and self.room.links.get(pk) is not link)
                    or (not link and not self.room.studio.gateway(pk))):
                raise HTTPException(409, "目标节点已变化，请重新选择")
            raw = await self.room.file_request(pk, mesh.UPLOAD, 8192, body=doc.body, filename=filename,
                                               query="device=" + quote(device))
            return receipt(raw, sha, plate)


def receipt(raw, sha, plate):
    try:
        staged = json.loads(raw)
        if (not mesh.TOKEN.fullmatch(staged["upload"]) or not isinstance(staged["model"], str)
                or staged["sha256"] != sha or plate not in staged["plates"]
                or not all(number(p, 9999) for p in staged["plates"])):
            raise ValueError
        return {k: staged[k] for k in ("upload", "model", "plates", "sha256")}
    except INVALID:
        raise HTTPException(502, "目标节点未确认暂存文件和打印盘，请核对两端版本") from None
