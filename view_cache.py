"""Durable encrypted dashboard replicas with a bounded hot set. Never authorize from replicas."""
import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import shutil
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from starlette.responses import JSONResponse, Response

import device_support
import studio_queue_view
from file_cache import MIB, cache_path
from path_cache import RESERVE

log = logging.getLogger("uvicorn.error")
MAX_AGE = 7 * 86400
MAX_ENTRY = 12 * MIB
MAX_SIZE = 32 * MIB
MAX_KEYS = 256
CATALOGS = ("materials", "timeline")


def durable(name):
    return name in {"devices", "host", "files", "report", "materials", "timeline"} or name.startswith(("history/", "archive/"))


def usable(name, age):
    # Durable, authenticated reads survive a receiver clock correction.
    # A negative age is never eligible for a live hit or an ephemeral slot.
    return 0 <= age < MAX_AGE or (durable(name) and math.isfinite(age))

# Identical successful checks advance freshness in RAM. Checkpoint only
# occasionally on the Pi's SD card. Changed data is persisted immediately.
CHECKPOINT = 300
VIEW_HEADER = "x-lab-view"
MODES = {"first", "settle", "refresh", "progress"}
PROGRESS_WAIT = 0.2
ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RecursionError, OverflowError)


PACKED = "application/vnd.labtender.view+zlib"
SAME = "application/vnd.labtender.unchanged"


async def respond(req, data):
    # Only signed paired GETs can negotiate compact transport. No browser cache.
    if req.headers.get("accept") != PACKED or not req.scope.get("labtender.mesh", lambda: False)():
        return data
    def pack():
        raw = data.model_dump_json().encode() if hasattr(data, "model_dump_json") else json.dumps(
            data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        tag = hashlib.sha256(raw).hexdigest()
        if req.headers.get("x-lab-base") == tag:
            return Response(tag, media_type=SAME)
        return Response(zlib.compress(raw, 1), media_type=PACKED)
    return await asyncio.to_thread(pack)


def unpack(mime, raw, previous, limit):
    if mime == SAME:
        if previous and len(previous) <= limit and hashlib.sha256(previous).hexdigest().encode() == raw:
            return previous
        raise HTTPException(502, "快照校验失败")
    if mime == PACKED:
        try:
            decoder = zlib.decompressobj()
            data = decoder.decompress(raw, limit + 1)
            if decoder.eof and not decoder.unused_data and 0 < len(data) <= limit:
                return data
        except zlib.error:
            pass
        raise HTTPException(502, "快照压缩数据不完整或超限")
    return raw  # older nodes serve plain JSON


def mode(request):
    value = request.headers.get(VIEW_HEADER)
    return value if value in MODES and not request.scope.get("labtender.mcp") and "labtender.mesh" not in request.scope else None


@dataclass(frozen=True)
class Record:
    data: bytes
    stamp: float
    live: bool = False
    seen: float = field(default_factory=time.monotonic, compare=False, repr=False)

    @property
    def age(self):
        age = time.time() - self.stamp
        return max(age, time.monotonic() - self.seen) if self.live and age >= 0 else age


@dataclass(frozen=True)
class View:
    record: Record | None = None
    refreshing: bool = False
    stale: bool = False
    denied: bool = False
    pending: str | None = None

    def headers(self):
        h = {"Cache-Control": "private, no-store"}
        if self.refreshing:
            h["X-Lab-Refreshing"] = "1"
        if self.pending:
            h["X-Lab-Pending"] = self.pending
        if self.record and self.stale:
            h["X-Lab-Snapshot"] = str(int(self.record.stamp))
        return h


def summary(views):
    stale = [v.record.stamp for v in views if v.stale and v.record]
    return dict(denied=any(v.denied for v in views), refreshing=sum(v.refreshing for v in views),
                pending=[v.pending for v in views if v.pending],
                snapshots=len(stale), oldest=int(min(stale)) if stale else None)


class Store:
    """Disposable encrypted cache, separate from archives, file LRU and recovery backups."""
    def __init__(self, home):
        self.path = cache_path(home).with_name("views.sqlite3") if home else None
        self.lock = threading.Lock()

    def _open(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        return sqlite3.connect(self.path, timeout=0.25)

    def run(self, fn, default=None):
        if not self.path:
            return default
        try:
            with self.lock, closing(self._open()) as db, db:
                db.execute("PRAGMA auto_vacuum=FULL")
                db.execute("""CREATE TABLE IF NOT EXISTS views(
                    peer BLOB, slot BLOB, stamp REAL, size INTEGER, body BLOB,
                    PRIMARY KEY(peer,slot))""")
                if "durable" not in {row[1] for row in db.execute("PRAGMA table_info(views)")}:
                    db.execute("ALTER TABLE views ADD COLUMN durable INTEGER NOT NULL DEFAULT 0")
                return fn(db)
        except ERRORS:
            log.warning("Dashboard snapshot storage unavailable")
            return default

    @staticmethod
    def slot(key, name):
        return hmac.digest(key, name.encode(), "sha256")

    def missing_catalogs(self, keys):
        # Only probe the primary key index. A locked or unavailable store
        # leaves presence unknown, so normal reads can still retry later.
        def select(db):
            return {(pk, name, key) for pk, key in keys.items() for name in CATALOGS
                    if not db.execute("SELECT 1 FROM views WHERE peer=? AND slot=?",
                                      (hashlib.sha256(pk.encode()).digest(), self.slot(key, name))).fetchone()}
        return self.run(select)

    def read(self, pk, name, key):
        # Use the full primary key. A slot-only scan on every restored
        # history page otherwise becomes quadratic in the archive size.
        peer = hashlib.sha256(pk.encode()).digest()
        slot = self.slot(key, name)
        def load(db):
            row = db.execute("SELECT stamp,body FROM views WHERE peer=? AND slot=? AND length(body)<=?",
                             (peer, slot, MAX_ENTRY+64)).fetchone()
            if row:
                from cryptography.exceptions import InvalidTag
                stamp, body = row
                try:
                    if usable(name, time.time()-stamp):
                        packed = AESGCM(key).decrypt(body[:12], body[12:], slot + stamp.hex().encode())
                        decoder = zlib.decompressobj()
                        data = decoder.decompress(packed, MAX_ENTRY + 1)
                        if decoder.eof and not decoder.unused_data and 0 < len(data) <= MAX_ENTRY:
                            return Record(data, stamp)
                except (InvalidTag, zlib.error, AttributeError, *ERRORS):
                    pass
                db.execute("DELETE FROM views WHERE peer=? AND slot=?", (peer, slot))
        return self.run(load)

    def save(self, pk, name, key, record, valid):
        def write(db):
            if not valid() or shutil.disk_usage(self.path.parent).free < RESERVE+2*len(record.data):
                return
            slot = self.slot(key, name)
            nonce = os.urandom(12)
            packed = zlib.compress(record.data, 1)
            body = nonce + AESGCM(key).encrypt(nonce, packed, slot + record.stamp.hex().encode())
            if not valid():
                return
            db.execute("INSERT OR REPLACE INTO views VALUES(?,?,?,?,?,?)",
                       (hashlib.sha256(pk.encode()).digest(), slot, record.stamp, len(record.data), body, durable(name)))
            total = 0
            for i, (row, size, stamp) in enumerate(db.execute(
                    "SELECT rowid,size,stamp FROM views WHERE durable=0 ORDER BY stamp DESC").fetchall()):
                total += size
                if i >= MAX_KEYS or total > MAX_SIZE or not 0 <= time.time()-stamp < MAX_AGE:
                    db.execute("DELETE FROM views WHERE rowid=?", (row,))
            return True
        return self.run(write)

    def discard_slot(self, pk, name, key):
        if self.path and self.path.exists():
            peer = hashlib.sha256(pk.encode()).digest()
            self.run(lambda db: db.execute("DELETE FROM views WHERE peer=? AND slot=?",
                                           (peer, self.slot(key, name))))

    def discard(self, pk):
        if self.path and self.path.exists():
            if pk is None:
                self.run(lambda db: db.execute("DELETE FROM views"))
            else:
                self.run(lambda db: db.execute("DELETE FROM views WHERE peer=?",
                                              (hashlib.sha256(pk.encode()).digest(),)))


class ReadBudget:
    """Limit contention at the first hop, including several peers behind one relay."""
    def __init__(self):
        self.active = {}
        self.background = set()
        self.changed = asyncio.Event()

    def promote(self, task):
        if task in self.background:
            self.background.remove(task)
            self.changed.set()

    @asynccontextmanager
    async def slot(self, gateway):
        task = asyncio.current_task()
        while True:
            # The direct route can disappear while this request is queued.
            hop = gateway()
            on_path = sum(value == hop for value in self.active.values())
            # Leave space for a user opening a different view. Joining a
            # queued background read promotes that exact task instead of
            # opening another connection for the same resource.
            if (len(self.active) < 4 and on_path < 2 and
                    (task not in self.background or
                     (not on_path and len(self.background.intersection(self.active)) < 2))):
                break
            self.changed.clear()
            await self.changed.wait()
        self.active[task] = hop
        try:
            yield
        finally:
            del self.active[task]
            self.changed.set()


class Views:
    """Return a snapshot immediately. All browsers share one refresh per paired resource."""
    def __init__(self, room, home):
        self.room = room
        self.store = Store(home)
        self.records = OrderedDict()
        self.catalog_index = {}
        self.failures = {}
        self.pending = {}
        self.reads = {}
        self.saves = set()
        self.dirty = OrderedDict()
        self.written = {}
        self.closed = False
        self.budget = ReadBudget()
        self.completed = asyncio.Event()
        self.last_devices = {}
        self.reconciled = {}
        self.unfinished = {}
        self.restored = {}
        self.started = False
        self.purged = False

    async def start(self):
        """Restore display-only hardware and device summaries. Larger views are lazy."""
        self.started = True

        async def restore(pk):
            await self.lookup(pk, "host")
            saved = await self.lookup(pk, "devices")
            key = self.key(pk)
            if saved and pk not in self.last_devices and key:
                self.last_devices[pk] = (saved.stamp, device_support.devices(json.loads(saved.data)), key)
                self.restored[pk] = key
        await asyncio.gather(*(restore(pk) for pk in list(self.room.links)))
        keys = {pk: key for pk in self.room.links if (key := self.key(pk))}
        if self.store.path and keys:
            await self._index_catalogs(keys)

    async def _index_catalogs(self, keys):
        missing = await asyncio.to_thread(self.store.missing_catalogs, keys)
        if missing is None:
            return
        for pk, key in keys.items():
            if self.key(pk) == key:
                # A fetch may have finished while SQLite was reading the index.
                absent = {name for name in CATALOGS
                          if (pk, name, key) in missing and (pk, name, key) not in self.records}
                self.catalog_index[pk] = key, absent

    def missing_views(self, pk):
        key, missing = self.catalog_index.get(pk, (None, ()))
        if not missing or key != self.key(pk):
            return []
        return [name for name in CATALOGS if name in missing and not self.denied((pk, name, key))]

    def catalog_hints(self, pk):
        absent = self.missing_views(pk)
        return {"missingViews": absent} if absent else {}

    def devices(self, pk):
        stamp, rows, key = self.last_devices.get(pk, (0, None, None))
        if rows is not None and key and self.key(pk) == key:
            return stamp, rows
        return 0, None

    def host(self, pk):
        record = self.records.get((pk, "host", self.key(pk)))
        if record:
            return json.loads(record.data)

    def observe(self, pk, rows, stamp, detail=None):
        key = self.key(pk) if self.started else None
        if not key:
            return
        if detail and detail["nodeId"] == self.room.links[pk]["node"]:
            host = {k: detail[k] for k in ("nodeId", "name", "locationName", "hardware")}
            self.save(pk, "host", Record(json.dumps(host).encode(), float(stamp)))
        # Keep the latest safe state in memory, independently of disk write frequency.
        # Keep a bounded, non-executable queue summary. No job handles,
        # control tickets, camera, addresses or live sensor values.
        fields = ("id", "name", "kind", "state", "updated", "progress", "physical", "model",
                  "templateId", "templateName", "categoryId", "categoryLabel", "openFrame")
        previous = self.last_devices.get(pk)
        if previous and previous[2] != key:
            previous = None
        prior = {r["id"]: r for r in previous[1]} if previous else {}
        safe = [dict({k: r[k] for k in fields if k in r and not isinstance(r[k], (list, dict))},
                     online=False, panels=[], materials=[], errors=[], temperatures={}, task=None,
                     minutes=None, layer=None, layers=None,
                     **studio_queue_view.retain(r, prior.get(r["id"]), stamp)) for r in device_support.devices(rows)]
        self.last_devices[pk] = stamp, safe, key
        checkpoint = self.records.get((pk, "devices", key))

        def signature(items):
            return [(r["id"], r["name"], r.get("state"), r.get("physical"),
                     r.get("queueSnapshot", {}).get("queue")) for r in items]
        if previous and signature(previous[1]) != signature(safe):
            self.invalidate(pk)
        elif checkpoint and 0 <= stamp-checkpoint.stamp < 60:
            return
        self._checkpoint_devices(pk, stamp, safe)

    def _checkpoint_devices(self, pk, stamp, rows):
        try:
            data = json.dumps(rows, allow_nan=False, separators=(",", ":")).encode()
        except ERRORS:
            return
        self.save(pk, "devices", Record(data, float(stamp)))

    def invalidate(self, pk):
        """A write or a new job supersedes even an in-flight read."""
        self.disconnect(pk)
        for slot in list(self.unfinished):
            if slot[0] == pk:
                del self.unfinished[slot]
        for k, task in list(self.pending.items()):
            if k[0] == pk:
                self.pending.pop(k)
                task.cancel()

    def scope(self):
        # An opaque, non-authorizing invalidation tag for this dashboard tab.
        scope = sorted((pk, link["node"], link.get("cacheEpoch", ""), self.room.can_snapshot(pk))
                       for pk, link in self.room.links.items())
        return hashlib.sha256(json.dumps([self.room.identity.get("nodeId"), scope]).encode()).hexdigest()[:24]

    def key(self, pk):
        if self.closed or not self.room.can_snapshot(pk):
            return
        state = self.room.state
        link = self.room.links[pk]
        scope = ["labtender-views-v1", state["host"], pk, link["owner"], link["node"],
                 link["key"], link.get("cacheEpoch", "")]
        return hmac.digest(self.room.key.private_bytes_raw(), json.dumps(scope).encode(), "sha256")

    def forget(self, pk=None):
        for d in (self.unfinished, self.reconciled, self.records, self.failures, self.pending, self.reads, self.dirty, self.written):
            for k in list(d):
                if pk is None or k[0] == pk:
                    obj = d.pop(k)
                    if isinstance(obj, asyncio.Task) and obj is not asyncio.current_task():
                        obj.cancel()
        if pk is None:
            self.catalog_index.clear()
            self.last_devices.clear()
            self.restored.clear()
        else:
            self.catalog_index.pop(pk, None)
            self.last_devices.pop(pk, None)
            self.restored.pop(pk, None)
        # Pair removal is rare. Serialize it behind any in-progress save so a
        # late response cannot restore a removed pairing after process restart.
        if not self.purged:
            self.store.discard(pk)
            self.purged = pk is None

    def disconnect(self, pk):
        for slot in list(self.reconciled):
            if slot[0] == pk:
                del self.reconciled[slot]
        for k, record in list(self.records.items()):
            if k[0] == pk and record.live:
                self.records[k] = Record(record.data, record.stamp)
        for k in list(self.failures):
            if k[0] == pk and not self.denied(k):
                del self.failures[k]

    def _remember(self, k, value):
        self.purged = False
        pk, name, key = k
        if (known := self.catalog_index.get(pk)) and known[0] == key:
            known[1].discard(name)
        self.records[k] = value
        self.records.move_to_end(k)
        used = sum(len(r.data) for r in self.records.values())
        while len(self.records) > MAX_KEYS or used > MAX_SIZE:
            key = next((slot for slot in self.records if slot not in self.dirty and slot != k
                        and slot != getattr(self, "writing", None)), None)
            if key is None:
                break
            old = self.records.pop(key)
            self.dirty.pop(key, None)
            self.written.pop(key, None)
            used -= len(old.data)

    async def _restore(self, k):
        pk, name, key = k
        try:
            value = await asyncio.to_thread(self.store.read, pk, name, key)
            if value and self.key(pk) == key and k not in self.records:
                self._remember(k, value)
                self.written[k] = value.stamp
        finally:
            if self.reads.get(k) is asyncio.current_task():
                del self.reads[k]

    async def lookup(self, pk, name):
        key = self.key(pk)
        if not key:
            return
        k = pk, name, key
        if self.denied(k):
            return
        if k not in self.records and self.store.path:
            if k not in self.reads:
                self.reads[k] = asyncio.create_task(self._restore(k))
            await asyncio.wait([self.reads[k]])
        value = self.records.get(k)
        if value and self.key(pk) == key:
            if usable(name, value.age):
                if value.live and value.age < 0:
                    self.records[k] = value = Record(value.data, value.stamp)
                self.records.move_to_end(k)
                return value
            self.records.pop(k, None)
            self.dirty.pop(k, None)
            self.written.pop(k, None)

    def save(self, pk, name, value):
        key = self.key(pk)
        if not key or not 0 < len(value.data) <= MAX_ENTRY:
            return
        k = pk, name, key
        old = self.records.get(k)
        if old and old.data == value.data:
            # Reuse bytes so a revalidation cannot invalidate an in-flight save.
            value = Record(old.data, value.stamp, value.live, value.seen)
        else:
            self.written.pop(k, None)
        self._remember(k, value)
        last = self.written.get(k)
        if not self.started or not self.store.path or k not in self.records:
            return
        if last is not None and 0 <= value.stamp - last < CHECKPOINT:
            return
        # A single bounded writer coalesces rapid changes by slot. Never
        # occupy the worker pool with threads waiting on the SQLite lock.
        self.dirty[k] = None
        if not self.saves:
            self.saves.add(asyncio.create_task(self._flush()))

    async def _flush(self):
        try:
            while self.dirty:
                k, _ = self.dirty.popitem(last=False)
                self.writing = k
                pk, name, key = k
                # Newly admitted peers were not present at startup. Use the
                # single writer so a large join never fans out SQLite work.
                if name == "devices" and self.catalog_index.get(pk, (None,))[0] != key:
                    await self._index_catalogs({pk: key})
                value = self.records.get(k)
                if not value or not usable(k[1], value.age):
                    continue
                last = self.written.get(k)
                if last is not None and 0 <= value.stamp - last < CHECKPOINT:
                    continue

                def valid():
                    current = self.records.get(k)
                    return current is not None and current.data is value.data

                if await asyncio.to_thread(self.store.save, *k, value, valid) and valid():
                    self.written[k] = value.stamp
        finally:
            self.writing = None
            self.saves.discard(asyncio.current_task())

    def denied(self, k):
        failure = self.failures.get(k)
        return failure is not None and failure[2]

    def online(self, pk):
        return self.room.replica_target(pk) is not None

    def pending_ids(self):
        # Ephemeral change hints, not resource identifiers or credentials.
        return sorted(t.get_name() for t in self.pending.values() if t not in self.budget.background)

    def _finished(self, task):
        if task in self.budget.background:
            self.budget.background.discard(task)
        else:
            # Every subscriber gets the same edge, including other tabs.
            # A slow consumer samples the latest set instead of queuing events.
            self.completed.set()
            self.completed = asyncio.Event()

    async def _fetch(self, k, fetch, link, prior):
        pk, name, key = k
        def gateway():
            path = self.room.replica_target(pk)
            return path.nodes[1] if path and not isinstance(path, str) else link["node"]
        try:
            async with self.budget.slot(gateway):
                if not self.online(pk) or self.key(pk) != key or self.room.links.get(pk) is not link:
                    return
                started = time.monotonic()
                data = await fetch(prior.data if prior else None)
                if not isinstance(data, bytes) or not 0 < len(data) <= MAX_ENTRY:
                    raise ValueError("Invalid dashboard view")
                if (self.pending.get(k) is asyncio.current_task() and self.online(pk)
                        and self.key(pk) == key and self.room.links.get(pk) is link):
                    self.save(pk, name, Record(data, time.time(), True, started))
                    self.failures.pop(k, None)
        except (HTTPException, AttributeError, *ERRORS) as exc:
            if self.pending.get(k) is asyncio.current_task() and self.key(pk) == key:
                n = min(self.failures.get(k, (0,))[0]+1, 5)
                denied = isinstance(exc, HTTPException) and exc.status_code in (401, 403)
                self.failures[k] = (n, time.monotonic() + 2**n, denied or self.denied(k))
                if denied:
                    # Do not serve old contents after a signed access denial.
                    # Other resources from the same peer remain independent.
                    self.records.pop(k, None)
                    self.dirty.pop(k, None)
                    self.written.pop(k, None)
                    await asyncio.to_thread(self.store.discard_slot, pk, name, key)
                if len(self.failures) > MAX_KEYS:
                    self.failures.pop(next(iter(self.failures)))
        finally:
            if self.pending.get(k) is asyncio.current_task():
                del self.pending[k]

    async def read(self, pk, name, fetch, ttl, action):
        key = self.key(pk)
        if not key:
            return View()
        k = pk, name, key
        value = await self.lookup(pk, name)
        if self.key(pk) != key:
            return View()
        online = self.online(pk)
        if not online:
            self.disconnect(pk)
            return View(value, stale=True, denied=self.denied(k))
        due = not value or not value.live or value.age >= ttl or action == "refresh" or k in self.failures
        # Progress checks inspect the original batch; they cannot start a
        # new round just because another peer outlived a short TTL.
        capacity = 48 if action == "sync" else 64
        if due and action != "progress" and k not in self.pending and len(self.pending) < capacity and (
                action == "refresh" or time.monotonic() >= self.failures.get(k, (0, 0))[1]):
            job = asyncio.create_task(self._fetch(k, fetch, self.room.links[pk], value), name=secrets.token_hex(8))
            self.pending[k] = job
            job.add_done_callback(self._finished)
            if action == "sync":
                self.budget.background.add(job)
        task = self.pending.get(k)
        if task and action != "sync":
            self.budget.promote(task)
        if task and action in ("settle", "sync", "progress"):
            # Browser navigation/cancellation must not abort the refresh for everyone.
            await asyncio.wait([task], timeout=PROGRESS_WAIT if action == "progress" else None)
            if self.key(pk) != key:
                return View()
            if self.denied(k):
                return View(denied=True)
            if self.pending.get(k) is task:
                return View(value, refreshing=True, stale=True, pending=task.get_name())
            value = self.records.get(k)
            if value and not usable(name, value.age):
                value = None
            return View(value, stale=not value or not value.live or value.age < 0 or k in self.failures
                        or not self.online(pk))
        if self.denied(k):
            return View(denied=True)
        return View(value, refreshing=bool(task), stale=due or bool(task) or k in self.failures,
                    pending=task.get_name() if task else None)

    async def replicate(self, pk, link):
        """Advance one peer without a browser. Share pending reads with the dashboard."""
        from studio_report import read_source
        from urllib.parse import urlencode

        async def pull(name, path, query, ttl):
            async def fetch(previous):
                async with asyncio.timeout(22):
                    raw = await self.room.file_request(pk, path, 2*MIB, query=query,
                                                       compact=True, previous=previous)
                    return projection(name, raw, link["node"])
            return await self.read(pk, name, fetch, ttl, "sync")

        key = self.key(pk)
        if not key or not self.online(pk) or self.room.links.get(pk) is not link:
            return
        # Each gateway already admits only one background read at a time.
        # After a short connection window, give the next turn to unread views
        # and unfinished pages before refreshing the same first few resources.
        # Only cursors survive a disconnect. Every read rechecks current access.
        scope = pk, key
        # A receiver can restart between two short connections. Walk the
        # authenticated pages already on disk once, filling holes first. Do
        # not write a second journal or mark a saved response as live.
        resume = self.restored.pop(pk, None) == key
        refresh = {}
        queue = self.unfinished.setdefault(scope, OrderedDict())
        if not queue:
            for name in ("materials", "timeline", "report", "files"):
                if name != "files" or self.room.files:
                    queue[(name, "")] = (0, None)
            for row in self.devices(pk)[1] or []:
                if valid_device(row["id"]):
                    queue[("history", row["id"])] = (0, None)

        def current():
            return (self.unfinished.get(scope) is queue and self.room.links.get(pk) is link
                    and self.key(pk) == key)

        while (queue or refresh) and current() and self.online(pk):
            if not queue:
                # On a healthy link revalidate the deferred views this turn.
                queue.update(refresh)
                refresh.clear()
                resume = False
            (kind, device), (cursor, head) = queue.popitem(last=False)
            name = history_slot(device, cursor) if kind == "history" else kind
            if resume or kind == "history":
                prior = await self.lookup(pk, name)
                if not current():
                    return
                if resume and prior and not cursor:
                    refresh[(kind, device)] = (0, None)
                    if kind != "history":
                        continue
            if kind == "materials":
                await pull(kind, "/api/v1/materials", "", 30)
                continue
            if kind == "timeline":
                await pull(kind, "/api/v1/print-timeline", "days=7", 60)
                continue
            if kind == "report":
                await read_source(self.room, pk, "sync", asyncio.Semaphore(1))
                continue
            if kind == "files":
                if self.room.files:
                    await self.room.files.catalog(pk, link, "sync")
                continue
            slot = pk, device, key
            if prior and (resume or (cursor and prior.live and prior.age < 3600)):
                page = prior
            else:
                query = dict(device=device, limit=10)
                if cursor:
                    query["before"] = cursor
                view = await pull(name, "/api/v1/print-history", urlencode(query), 30 if not cursor else 3600)
                # A link may disappear between saving a validated page and
                # waking this waiter. Its cursor remains safe for a later GET.
                if not view.record or (view.stale and prior and view.record.stamp <= prior.stamp):
                    if cursor and not self.online(pk):
                        queue[(kind, device)] = cursor, head
                    continue
                page = view.record
            if not current():
                return
            if not cursor:
                head = hashlib.sha256(page.data).digest()
                checked = self.reconciled.get(slot)
                if checked and checked[0] == head and time.monotonic() < checked[1]:
                    continue
            data = json.loads(page.data)
            if not data.get("more"):
                if not resume and self.online(pk) and page.live:
                    self.reconciled[slot] = (head, time.monotonic() + 3600)
                continue
            if data["items"]:
                last = data["items"][-1]["id"]
                if type(last) is int and last > 0 and (not cursor or last < cursor):
                    queue[(kind, device)] = last, head
                    await asyncio.sleep(0 if prior else 0.1)

    async def maintain(self):
        workers = {}
        async def sync(pk, link):
            try:
                await self.replicate(pk, link)
            except Exception:
                log.exception("Dashboard replication interrupted")
        try:
            while True:
                for pk, link in list(self.room.links.items()):
                    if pk not in workers and self.key(pk) and self.online(pk):
                        workers[pk] = asyncio.create_task(sync(pk, link))
                await asyncio.sleep(15)
                workers = {pk: task for pk, task in workers.items() if not task.done()}
        finally:
            for task in workers.values():
                task.cancel()
            await asyncio.gather(*workers.values(), return_exceptions=True)

    async def search_history(self, pk, device, before, term, limit):
        key = self.key(pk)
        cursor, matches, oldest = 0, [], time.time()
        while key and self.key(pk) == key:
            record = await self.lookup(pk, history_slot(device, cursor))
            if not record or self.key(pk) != key:
                raise HTTPException(503, "历史尚未同步完整")
            oldest = min(oldest, record.stamp)
            data = json.loads(record.data)
            for row in data["items"]:
                if (not row.get("open") and (not before or row["id"] < before)
                        and term in (row.get("task", "") + " " + row.get("printer", "")).lower()):
                    matches.append(row)
            if len(matches) > limit or not data.get("more") or not data["items"]:
                return JSONResponse(dict(items=matches[:limit], more=len(matches)>limit, localHistory=True),
                                    headers=View(Record(b"", oldest), stale=True).headers())
            last = data["items"][-1]["id"]
            if type(last) is not int or last <= 0 or (cursor and last >= cursor):
                break
            cursor = last
        raise HTTPException(503)

    async def proxy(self, pk, path, request):
        """Only explicitly allowlisted dashboard GETs can use a snapshot."""
        if request.method != "GET" or request.scope.get("labtender.mcp") or "labtender.mesh" in request.scope:
            return
        action = mode(request)
        query = request.query_params
        device = query.get("device", "")
        if (action and path == "/api/v1/print-history" and valid_device(device)
                and not self.online(pk) and len(query) == len(query.multi_items())
                and set(query) <= {"device", "limit", "before", "q"}
                and query.get("limit") == "10" and len(query.get("q", "")) <= 128
                and query.get("before", "0").isascii() and query.get("before", "0").isdigit() and len(query.get("before", "")) <= 19
                and ("before" in query or "q" in query)):
            before = int(query.get("before", "0"))
            head = await self.lookup(pk, history_slot(device, 0))
            if before and head and not json.loads(head.data).get("more"):
                raise HTTPException(503)
            return await self.search_history(pk, device, before, query.get("q", "").strip().lower(), 10)
        if (path == "/api/v1/print-history" and len(query.multi_items()) == 2
                and query.get("limit") == "10" and valid_device(device)):
            name, ttl = "history/"+device, 12
        elif action and path == "/api/v1/materials" and not query:
            name, ttl = "materials", 9
        elif action and path == "/api/v1/print-timeline" and query.multi_items() == [("days", "7")]:
            name, ttl = "timeline", 30
        else:
            return
        if not action and self.online(pk):
            return  # ordinary live GETs keep streaming as before
        key = self.key(pk)
        if not key:
            return
        link = self.room.links[pk]
        async def fetch(prior):
            async with asyncio.timeout(22):
                raw = await self.room.file_request(pk, path, 2*MIB, query=str(query), compact=True, previous=prior)
            return projection(name, raw, link["node"])
        view = await self.read(pk, name, fetch, ttl, action)
        if (name in CATALOGS and not (view.record or view.refreshing or view.denied)
                and not self.online(pk) and self.store.path and self.catalog_index.get(pk, (None,))[0] != key):
            # The first overview may still be queued behind a slow disk.
            await self._index_catalogs({pk: key})
        if self.key(pk) != key or self.room.links.get(pk) is not link:
            raise HTTPException(403)
        if (view.denied or self.denied((pk, name, key))) and not view.refreshing:
            raise HTTPException(403, headers={"X-Lab-View-Denied": "1", "Cache-Control": "no-store"})
        if not view.record:
            if view.refreshing:
                return JSONResponse(dict(nodeId=link["node"], items=[]), headers=view.headers())
            # The route may disappear between the dashboard frame and this
            # optional read. A confirmed cache miss is not an empty inventory.
            if name in CATALOGS and not self.online(pk) and name in self.missing_views(pk):
                return Response(status_code=204, headers=view.headers() | {"X-Lab-View-Missing": "1"})
            raise HTTPException(503, "暂时无法读取对方节点")
        if view.stale:
            data = json.loads(view.record.data)
            if name.startswith("history/") and data.get("more") and data["items"]:
                cursor = data["items"][-1]["id"]
                data["localHistory"] = bool(await self.lookup(pk, history_slot(device, cursor)))
                if self.key(pk) != key:
                    raise HTTPException(403)
            if name == "materials":
                for row in data["items"] + data.get("ribbons", []):
                    row["loaded"] = False
            else:
                data["items"] = [r for r in data["items"] if not r.get("open")]
            return JSONResponse(data, headers=view.headers())
        return Response(view.record.data, media_type="application/json", headers=view.headers())

    async def close(self):
        # A graceful restart can retain progress received since the last checkpoint.
        # Never advance the timestamp of a node we did not hear from again.
        for pk in self.last_devices:
            stamp, rows = self.devices(pk)
            if rows is not None:
                self._checkpoint_devices(pk, stamp, rows)
        self.closed = True
        jobs = list(self.pending.values()) + list(self.reads.values())
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, *self.saves, return_exceptions=True)


def valid_device(device):
    return (isinstance(device, str) and 1 <= len(device) <= 96 and device.isascii()
            and device.replace("_", "").replace("-", "").isalnum())


def history_slot(device, cursor):
    return f"archive/{device}/{cursor}" if cursor else "history/" + device


def projection(name, raw, node):
    data = json.loads(raw)
    if (not isinstance(data, dict) or not isinstance(data.get("items"), list)
            or data.get("error") or data.get("partial")):
        raise ValueError("Incomplete view")
    if name.startswith(("history/", "archive/")):
        device = name.split("/")[1]
        rows = data["items"]
        bound = int(name.rsplit("/", 1)[1]) if name.startswith("archive/") else 2**63
        if (len(rows) > 10 or (data.get("more") and not rows)
                or any(row["device"] != device or row["nodeId"] != node or type(row["id"]) is not int
                       or not 0 < row["id"] < bound for row in rows)
                or len({row["id"] for row in rows}) != len(rows)
                or (data.get("more") and rows[-1]["id"] != min(row["id"] for row in rows))):
            raise ValueError("History identity mismatch")
    elif data.get("nodeId") != node:
        raise ValueError("Wrong node")
    if name == "materials":
        for row in data["items"] + data.get("ribbons", []):
            if not isinstance(row["id"], str) or row.get("nodeId", node) != node:
                raise ValueError("Invalid supply")
    if name == "timeline" and any(not isinstance(row["device"], str) for row in data["items"]):
        raise ValueError("Invalid timeline")
    return raw
