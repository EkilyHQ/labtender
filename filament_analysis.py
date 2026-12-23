"""Origin-owned, restartable statistics for completed plates.

The ledger queues only a digest, a plate number and an analyzer version. Workers
are pure functions of the verified archive. They never receive printer access,
names of jobs, price books, or the print-history database.
"""
import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
import zipfile
from dataclasses import dataclass

from fastapi import HTTPException

import compute
import compute_policy
import extrusion_index
import jobs
import slice_stats
from diagnostics import is_calibration

LOG = logging.getLogger("uvicorn.error")
MAX_REPLY = extrusion_index.MAX_BYTES


class Invalid(ValueError):
    pass


def encode(opts, detail):
    return json.dumps(dict(**opts, detail=detail), allow_nan=False, separators=(",", ":")).encode()


def decode(raw, options):
    from studio_report import Breakdown

    if not raw or len(raw) > MAX_REPLY:
        raise Invalid
    reply = json.loads(raw)
    if not isinstance(reply, dict) or "detail" not in reply:
        raise Invalid
    detail = reply.pop("detail")
    if reply != options:
        raise Invalid
    return "null" if detail is None else Breakdown.model_validate(detail).model_dump_json()


class Analyzer:
    id = capability = "filament-analysis"
    name = "耗材分析"
    version = "1.0.0"
    policy = compute_policy.ANALYSIS

    @staticmethod
    def validate(values):
        if (set(values) != {"provider", "sha256", "plate", "version"}
                or values["provider"] != Analyzer.id
                or not re.fullmatch(r"[a-f0-9]{64}", values["sha256"])
                or not re.fullmatch(r"[1-9][0-9]{0,3}", values["plate"])
                or values["version"] != str(slice_stats.VERSION)):
            raise Invalid("耗材分析版本或打印盘不匹配")
        return values

    def run(self, raw, opts, report):
        self.validate(opts)
        if len(raw) > jobs.LIMIT or hashlib.sha256(raw).hexdigest() != opts["sha256"]:
            raise Invalid("切片摘要不匹配")
        report("analyzing", 10)
        try:
            detail = slice_stats.analyze(raw, opts["sha256"], int(opts["plate"]), report)
        except (zipfile.BadZipFile, KeyError, ValueError, IndexError, OverflowError, EOFError):
            # A malformed plate is not zero usage. Only the owner may commit
            # a negative result; remote negatives get a local second opinion.
            detail = None
        report("verifying", 95)
        return encode(opts, detail)


@dataclass(frozen=True)
class Plate:
    sha: str
    plate: int
    version: int
    queued: int
    size: int

    @property
    def key(self):
        return self.sha, self.plate, self.version

    def options(self):
        return dict(provider=Analyzer.id, sha256=self.sha, plate=str(self.plate), version=str(self.version))


# Avoid speculative reading of BLOBs, scanning the file library or creating
# work for failed, active, cancelled, calibration and photo jobs.
# Recheck the entire containing folder chain before sharing, even if a
# parent folder moved to the recycle bin during scheduling.
SHAREABLE = """NOT EXISTS(SELECT 1 FROM file_info i WHERE i.sha=q.sha AND i.trashed>0)
    AND NOT EXISTS(WITH RECURSIVE ancestors(id) AS (
        SELECT folder FROM file_placements p WHERE p.sha=q.sha
        UNION SELECT f.parent FROM file_folders f JOIN ancestors a ON f.id=a.id)
        SELECT 1 FROM ancestors JOIN hidden_folders USING(id))"""
VISIBLE = f"""EXISTS(SELECT 1 FROM slice_files f WHERE f.sha=q.sha)
    AND {SHAREABLE}
    AND NOT EXISTS(SELECT 1 FROM plate_stats s WHERE s.sha=q.sha AND s.plate=q.plate AND s.version=q.version)"""


class Ledger:
    def __init__(self, history):
        self.history = history
        self.last_scan = None

    def next(self):
        h = self.history
        now = int(time.time())
        with h.lock, h.connection() as db:
            # Rebuild from terminal metadata on startup and on a new archive.
            # Do not run a ledger-wide SELECT on every telemetry sample.
            if self.last_scan != slice_stats.VERSION or h.stats_dirty or h.stats_pending:
                db.execute("DELETE FROM analysis_queue WHERE version<>?", (slice_stats.VERSION,))
                if self.last_scan != slice_stats.VERSION or h.stats_dirty:
                    old = {(sha, num) for sha, num in db.execute(
                        "SELECT sha,plate FROM plate_stats WHERE version=2")} if slice_stats.VERSION == 3 else set()
                    rows = db.execute("""SELECT f.sha,p.slice,p.task,r.print_id FROM prints p
                        JOIN print_files f ON p.id=f.print_id LEFT JOIN run_supply r ON r.print_id=p.id
                        WHERE p.open=0 AND p.state='FINISH' AND p.format IS NULL
                        AND p.ended IS NOT NULL""")
                    for sha, info, task, tracked in rows:
                        if is_calibration(task):
                            continue
                        try:
                            plate = json.loads(info)["plate"]
                        except (KeyError, ValueError, TypeError, RecursionError):
                            continue
                        if type(plate) is int and 1 <= plate <= 9999 and (tracked or (sha, plate) not in old):
                            h.stats_pending[sha, plate] = None
                db.executemany("""INSERT OR IGNORE INTO analysis_queue(sha,plate,version,queued)
                    SELECT ?,?,?,? WHERE EXISTS(SELECT 1 FROM slice_files WHERE sha=?)
                    AND NOT EXISTS(SELECT 1 FROM plate_stats WHERE sha=? AND plate=? AND version=?)""",
                    [(sha, plate, slice_stats.VERSION, now, sha, sha, plate, slice_stats.VERSION)
                     for sha, plate in h.stats_pending if re.fullmatch("[a-f0-9]{64}", sha)])
                db.commit()
                h.stats_pending.clear()
                h.stats_dirty = False
                self.last_scan = slice_stats.VERSION
            count, oldest, retry = db.execute(
                f"SELECT COUNT(*),MIN(queued),MIN(retry) FROM analysis_queue q WHERE {VISIBLE}"
            ).fetchone()
            row = db.execute(f"""SELECT q.sha,q.plate,q.version,q.queued,length(f.content)
                FROM analysis_queue q JOIN slice_files f ON q.sha=f.sha
                WHERE q.retry<=? AND {VISIBLE} ORDER BY q.queued, q.rowid LIMIT 1""", (now,)).fetchone()
            return count, oldest, retry, Plate(*row) if row else None

    def valid(self, plate):
        with self.history.lock:
            return bool(self.history.connection().execute(f"""SELECT 1 FROM analysis_queue q
                WHERE q.sha=? AND q.plate=? AND q.version=? AND {VISIBLE}""", plate.key).fetchone())

    def load(self, plate):
        with self.history.lock, self.history.connection() as db:
            if not db.execute(f"""SELECT 1 FROM analysis_queue q WHERE
                    q.sha=? AND q.plate=? AND q.version=? AND {VISIBLE}""", plate.key).fetchone():
                raise compute.Failed("归档已变更")
            content = db.execute("SELECT content FROM slice_files WHERE sha=?", (plate.sha,)).fetchone()[0]
            if not content or hashlib.sha256(content).hexdigest() != plate.sha:
                raise compute.Failed("本机归档校验失败")
            # On a crash, allow a worker already holding the input to expire.
            db.execute("""UPDATE analysis_queue SET retry=?
                          WHERE sha=? AND plate=? AND version=?""",
                       (int(time.time()) + compute.DEADLINE + 60, *plate.key))
        return content

    def store(self, plate, data, *, reused=False):
        with self.history.lock, self.history.connection() as db:
            if reused:
                # No archive was loaded on this route. Check the actual local
                # bytes, in bounded chunks, before attaching someone else's result.
                row = db.execute(f"""SELECT f.rowid FROM analysis_queue q JOIN slice_files f ON q.sha=f.sha
                    WHERE q.sha=? AND q.plate=? AND q.version=? AND {VISIBLE}""", plate.key).fetchone()
                if not row:
                    return False
                h = hashlib.sha256()
                with db.blobopen("slice_files", "content", row[0], readonly=True) as blob:
                    if len(blob) != plate.size:
                        return False
                    while chunk := blob.read(256 * 1024):
                        h.update(chunk)
                if h.hexdigest() != plate.sha:
                    return False
            saved = db.execute(f"""INSERT OR REPLACE INTO plate_stats(sha,plate,version,data)
                SELECT q.sha,q.plate,q.version,? FROM analysis_queue q
                WHERE q.sha=? AND q.plate=? AND q.version=? AND {VISIBLE}""",
                               (data, *plate.key)).rowcount
            if saved:
                compact = extrusion_index.save(db, plate.key, data)
                db.execute("UPDATE plate_stats SET data=? WHERE sha=? AND plate=? AND version=?", (compact, *plate.key))
            # Keep the intent while a file or its ancestor is hidden. Removing
            # the original permanently has a separate SQLite cascade.
            if saved or db.execute("SELECT 1 FROM plate_stats WHERE sha=? AND plate=? AND version=?",
                                    plate.key).fetchone():
                db.execute("DELETE FROM analysis_queue WHERE sha=? AND plate=? AND version=?", plate.key)
                self.history.stats_pending.pop((plate.sha, plate.plate), None)
            return bool(saved)

    def defer(self, plate, uncertain):
        with self.history.lock, self.history.connection() as db:
            db.execute("""UPDATE analysis_queue SET failures=min(10, failures+1),
                retry=max(?,?+min(3600,30*(1<<failures)))
                WHERE sha=? AND plate=? AND version=?""",
                       (int(time.time()) + (compute.DEADLINE if uncertain else 0), int(time.time()), *plate.key))

    def cached(self, opts, *, claiming=False):
        # Only a shareable source can answer a paired read. Never forward a miss.
        Analyzer.validate(opts)
        with self.history.lock:
            row = self.history.connection().execute(f"""SELECT q.data,u.data FROM plate_stats q JOIN slice_files f
                ON f.sha=q.sha LEFT JOIN plate_usage u USING(sha,plate,version)
                WHERE q.sha=? AND q.plate=? AND q.version=? AND {SHAREABLE}""",
                (opts["sha256"], int(opts["plate"]), int(opts["version"]))).fetchone()
            # A commit removes the queue entry and installs its result in
            # the same transaction. Never read these in separate snapshots:
            # "miss then no longer running" would launch a second analysis.
            if not row and claiming and self.history.connection().execute(
                f"""SELECT 1 FROM analysis_queue q WHERE q.sha=? AND q.plate=?
                    AND q.version=? AND {VISIBLE}""",
                (opts["sha256"], int(opts["plate"]), int(opts["version"]))).fetchone():
                return encode(opts, "running")
        if row and row[0] != "null":
            detail = json.loads(row[0])
            if row[1]:
                detail["extrusion"] = json.loads(row[1])
            raw = encode(opts, detail)
            decode(raw, opts)
            return raw


class Work:
    def __init__(self, coordinator, plate):
        self.service, self.plate = coordinator, plate
        self.route = None
        self.reserved = False
        self.delay = 0
        self.probe_after = time.monotonic() + compute.MAX_BACKOFF
        self.defer_until = None

    async def cached(self, *, claim):
        if not claim and time.monotonic() < self.probe_after:
            return False
        self.reserved = False
        self.probe_after = time.monotonic() + compute.MAX_BACKOFF
        # A competing claim is only a hint. Bound how long a stale peer
        # could delay local progress, and continue if its pairing goes away.
        can_wait = claim and (self.defer_until is None or time.monotonic() < self.defer_until)
        try:
            hit = await self.service.reuse(self.plate, wait=can_wait)
            if not hit and can_wait:
                # While our first request was in flight, a lower-ID peer
                # could have started and won the tie. Advertise the reservation
                # before checking those peers again, closing the crossing gap.
                self.reserved = True
                hit = await self.service.reuse(self.plate, wait=True, lower_only=True)
            if hit:
                self.service.local_retry.discard(self.plate.key)
                return True
        except compute.SharedWorkPending:
            self.reserved = False
            self.defer_until = self.defer_until or time.monotonic() + compute.DEADLINE
            self.delay = min(compute.MAX_BACKOFF, max(compute.POLL, self.delay * 2))
            raise
        self.reserved = claim
        return False

    async def valid(self):
        return (self.service.plugins.allow_analysis(self.route)
                and await asyncio.to_thread(self.service.ledger.valid, self.plate))

    async def load(self, row):
        self.route = row["transport"]
        if not self.service.plugins.allow_analysis(self.route):
            raise compute.Failed("主机已停止接收分析任务")
        return await asyncio.to_thread(self.service.ledger.load, self.plate)

    async def accept(self, task):
        try:
            data = decode(task.data, self.plate.options())
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise compute.Failed("耗材统计格式或来源不匹配") from None
        if data == "null" and self.route != "local":
            self.service.local_retry.add(self.plate.key)
            raise compute.Failed("等待本机核实切片")
        if not await asyncio.to_thread(self.service.ledger.store, self.plate, data):
            raise compute.Failed("原归档已变更，不再写入")
        self.service.local_retry.discard(self.plate.key)


class Coordinator:
    def __init__(self, plugins, history):
        self.plugins, self.ledger = plugins, Ledger(history)
        self.pending = self.reused = 0
        self.oldest = self.retry = None
        self.task = self.work = None
        self.message = ""
        self.local_retry = set()

    def competing(self, opts, caller):
        # Deterministic tie-break only while both origins are acquiring.
        # An already-dispatched job takes precedence regardless of node id.
        task, work = self.task, self.work
        return bool(task and task.claimed and not task.cancelled and work and work.plate.options() == opts
                    and (work.reserved or self.plugins.room.identity["nodeId"] < caller))

    async def reuse(self, plate, *, wait=False, lower_only=False):
        if not self.plugins.allow_analysis("lan"):
            return False
        room = self.plugins.room
        opts = plate.options()
        path = f"{compute.WORK}/plate/{plate.sha}/{plate.plate}/{plate.version}"
        competing = False
        for pk, link in list(room.links.items()):
            if not self.plugins.allow_analysis("lan"):
                return False
            if lower_only and link["node"] >= room.identity["nodeId"]:
                continue
            if not room.connected(pk) or pk not in self.plugins.center_peers:
                continue
            try:
                async with asyncio.timeout(2):
                    reply = await room.file_request(pk, path, MAX_REPLY)
                if room.links.get(pk) is not link or not room.connected(pk) or not self.plugins.allow_analysis("lan"):
                    continue
                if reply == encode(opts, "running"):
                    competing = True
                    continue
                data = decode(reply, opts)
                if data != "null" and await asyncio.to_thread(self.ledger.store, plate, data, reused=True):
                    self.reused += 1
                    return True
            except (HTTPException, TimeoutError, ValueError, RecursionError, OSError, TypeError):
                continue
        if competing and wait:
            raise compute.SharedWorkPending
        return False

    async def tick(self):
        if self.ledger.history.error:
            return
        if self.task:
            if not self.task.runner.done():
                if (self.task.phase != "ready"
                        and not await asyncio.to_thread(self.ledger.valid, self.work.plate)
                        and self.task.phase != "ready" and not self.task.runner.done()):
                    self.plugins.scheduler.cancel(self.task)
                return
            if self.task.phase != "ready":
                self.message = self.task.message or "等待重新调度"
                await asyncio.to_thread(self.ledger.defer, self.work.plate, self.task.uncertain)
            self.task = self.work = None
        self.pending, self.oldest, self.retry, plate = await asyncio.to_thread(self.ledger.next)
        if not plate:
            if not self.pending:
                self.message = ""
            return
        if not self.plugins.analyzing:
            self.message = "本机已停用耗材分析"
            return
        if self.plugins.control_busy():
            self.message = "等待设备操作完成"
            return
        if not 0 < plate.size <= jobs.LIMIT:
            await asyncio.to_thread(self.ledger.store, plate, "null")
            return
        center = getattr(self.plugins.room, "center", None)
        if center and center.ready() and self.plugins.allow_analysis("lan"):
            from studio_workloads import analyze
            if await analyze(center, self, plate):
                return
        if plate.key not in self.local_retry and await self.reuse(plate):
            self.pending -= 1
            self.message = ""
            return
        self.work = Work(self, plate)
        try:
            self.task = self.plugins.scheduler.launch(
                uuid.uuid4().hex, plate.options(), None, source=self.work,
                age=max(0, time.time() - plate.queued), size=plate.size,
                target=self.plugins.room.identity["nodeId"] if plate.key in self.local_retry else None,
                validate_input=self.work.valid, consume=self.work.accept)
            self.message = ""
        except HTTPException:
            self.message = "等待调度队列空闲"

    async def maintain(self):
        try:
            await self.tick()
        except (sqlite3.Error, ValueError, OSError, RuntimeError) as exc:
            self.message = "统计队列暂不可用，稍后重试"
            LOG.warning("Analysis queue unavailable: %s", type(exc).__name__)
