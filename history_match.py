"""Backfill a completed print's archive without addressing any printer.

Automatic matches require a full, run-bound digest from the live collector or
a verified transfer. Similarity only affects the order of manual suggestions.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import secrets
import sqlite3
import time
import zipfile
import zlib
from dataclasses import dataclass
from urllib.parse import quote
from xml.etree import ElementTree as ET

from fastapi import HTTPException, Request

import file_folders
import jobs
import mesh
import new_jobs
import reprint
import shared_files
import slice_stats
from device_templates import runtime
from diagnostics import is_calibration

BASE = "/manage/history-links"
LOG = logging.getLogger("uvicorn.error")
STALE = "记录或文件状态已变更，请重新核对"
BROKEN = (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, RecursionError,
          ET.ParseError, zipfile.BadZipFile, OSError, zlib.error, EOFError)
QUERY = """SELECT p.id,p.device,p.printer,p.first,p.ended,p.task,p.identity,p.layers,p.slice,
             a.sha AS linked,x.print_id AS removed
           FROM prints p LEFT JOIN print_files a ON a.print_id=p.id
             LEFT JOIN removed_archives x ON x.print_id=p.id
           WHERE p.open=0 AND p.state='FINISH' AND p.format IS NULL AND p.ended IS NOT NULL"""


def visible(history, files):
    with history.lock:
        blocked = file_folders.trashed_files(history.connection())
    return [f for f in files if f["sha256"] not in blocked]


def canon(name):
    return name.removeprefix("Bambu Lab ").strip()


@dataclass(frozen=True)
class Run:
    row: dict
    info: dict
    revision: str
    digest: str | None
    plate: int | None
    model: str
    conflict: str = ""

    @property
    def automatic(self):
        return bool(not self.conflict and self.digest and self.model and not self.row["removed"])

    def public(self):
        r = self.row
        return dict(record=r["id"], printer=r["printer"], task=r["task"], first=r["first"],
                    ended=r["ended"], revision=self.revision, model=self.model,
                    sha256=self.digest, plate=self.plate, conflict=self.conflict,
                    removed=bool(r["removed"]), automatic=self.automatic)


def describe(db, row, model):
    proofs = [tuple(p) for p in db.execute("""SELECT sha,plate,model FROM slice_proofs
              WHERE print_id=? ORDER BY sha,plate,model""", (row["id"],))]
    stamp = hashlib.sha256(json.dumps([dict(row), proofs, canon(model)], sort_keys=True).encode()).hexdigest()
    try:
        info = json.loads(row["slice"] or "{}")
        if not isinstance(info, dict):
            raise ValueError
        hashes, plates, models = set(), set(), set()
        if model:
            models.add(canon(model))
        for sha, plate, machine in [*proofs, (info.get("sha256"), info.get("plate"), info.get("model"))]:
            if sha is not None:
                if not isinstance(sha, str) or not mesh.KEY.fullmatch(sha):
                    raise ValueError
                hashes.add(sha)
            if plate is not None:
                if not shared_files.number(plate, 9999):
                    raise ValueError
                plates.add(plate)
            if machine is not None:
                if not isinstance(machine, str) or not canon(machine):
                    raise ValueError
                models.add(canon(machine))
        if any(len(v) > 1 for v in (hashes, plates, models)):
            raise ValueError
        sha, plate = next(iter(hashes), None), next(iter(plates), None)
        detail = "" if model else "原设备未配置，无法核实机型"
        return Run(dict(row), info, stamp, sha, plate, canon(model), detail)
    except (TypeError, ValueError, RecursionError):
        return Run(dict(row), {}, stamp, None, None, model, "历史记录与传输凭据冲突，已停止关联")


def missing(history, models):
    with history.lock:
        db = history.connection()
        return [describe(db, row, models.get(row["device"], ""))
                for row in db.execute(QUERY + " AND a.sha IS NULL ORDER BY p.id DESC")
                if not is_calibration(row["task"])]


def check_run(run, sha):
    if run.conflict:
        raise HTTPException(409, run.conflict)
    if run.digest and run.digest != sha:
        raise HTTPException(409, "文件与这次打印的完整 SHA-256 不符")
    if match := re.search(r"-R[a-f0-9]{12}-([a-f0-9]{8})(?:\.gcode\.3mf)?$", run.row["task"], re.I):
        if not sha.startswith(match[1].lower()):
            raise HTTPException(409, "文件与原传输编号不符")


def inspect(run, printer, data, name, sha=None):
    """Same structural and printer checks as a new job, never stage it for printing."""
    if not 0 < len(data) <= jobs.LIMIT or not isinstance(name, str):
        raise HTTPException(400, "无效的原切片")
    doc, model = new_jobs.inspect_file(printer, data, quote(name, safe=""))
    if sha is not None and doc.sha256 != sha:
        raise HTTPException(409, "原件与文件库摘要不符")
    check_run(run, doc.sha256)
    if canon(model) != run.model or run.plate and run.plate not in doc.plates:
        raise HTTPException(409, "文件的机型或盘号与记录不符")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        paths = [n for n in z.namelist() if n.lower().endswith(".gcode")]
        if set(paths) != {f"Metadata/plate_{p}.gcode" for p in doc.plates}:
            raise HTTPException(409, "存在缺少校验码或无法识别的打印盘")
    return doc


def validate(run, doc, plate):
    if (not shared_files.number(plate, 9999) or plate not in doc.plates
            or run.plate and run.plate != plate):
        raise HTTPException(409, "请核对原切片的盘号")
    check_run(run, doc.sha256)
    try:
        name = jobs.filename(run.info.get("filename") or run.row["task"])
    except ValueError:
        name = doc.name
    try:
        obj = jobs.Archive(io.BytesIO(doc.data), name, plate)
        if obj.info["sha256"] != doc.sha256:
            raise ValueError
        plan = reprint.slice_plan(obj, uploaded=True)
        if canon(plan["model"]) != run.model:
            raise ValueError
        with zipfile.ZipFile(obj.buf) as z, z.open(obj.path) as gcode:
            levels = re.findall(rb"(?im)^;[ \t]*total layer number:[ \t]*(\d+)[ \t]*\r?$",
                                gcode.read(256 * 1024))
        if levels and run.row["layers"] and any(int(n) != run.row["layers"] for n in levels):
            raise HTTPException(409, "切片总层数与原任务不一致")
        if run.info.get("size") not in (None, len(doc.data)):
            raise HTTPException(409, "切片大小与原记录不符")
        meta = {**run.info, **{k: obj.info[k] for k in
                ("filename", "plate", "grams", "seconds", "size", "sha256") if k in obj.info}}
        meta.setdefault("uploadInfo", {"original": doc.upload_info["original"]})
        return json.dumps(meta, ensure_ascii=False, allow_nan=False)
    except BROKEN:
        raise HTTPException(409, "切片校验未通过，请核对机型、盘号和原始文件") from None


def link(history, run, doc, plate, *, automatic=False, authorized=lambda: True):
    if automatic and (not run.automatic or not run.plate and len(doc.plates) != 1):
        raise HTTPException(409, "缺少完整凭据或有多个打印盘，请手动核对")
    meta = validate(run, doc, plate)
    key = run.row["id"]
    sha = doc.sha256
    with history.lock, history.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(QUERY + " AND p.id=?", (key,)).fetchone()
        if (not row or is_calibration(row["task"]) or history.error
                or sha in file_folders.trashed_files(db) or not authorized()):
            raise HTTPException(409, STALE)
        if row["linked"]:
            if row["linked"] == sha and json.loads(row["slice"])["plate"] == plate:
                return False
            raise HTTPException(409, STALE)
        if describe(db, row, run.model).revision != run.revision:
            raise HTTPException(409, STALE)
        # Keep an independent archive reference, even for a temporary upload,
        # a recovered original, or a queue entry which may be removed later.
        added = db.execute("INSERT OR IGNORE INTO slice_files VALUES (?,?)", (sha, doc.data))
        if not added.rowcount:
            prior = db.execute("SELECT content FROM slice_files WHERE sha=?", (sha,)).fetchone()[0]
            if prior != doc.data:
                raise HTTPException(409, "本机同摘要归档内容异常，未覆盖")
        db.execute("INSERT INTO print_files VALUES (?,?)", (key, sha))
        db.execute("UPDATE prints SET slice=? WHERE id=?", (meta, key))
        db.execute("DELETE FROM removed_archives WHERE print_id=?", (key,))
        db.execute("""INSERT OR IGNORE INTO analysis_queue(sha,plate,version,queued)
                   SELECT ?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM plate_stats
                   WHERE sha=? AND plate=? AND version=?)""",
                   (sha, plate, slice_stats.VERSION, int(time.time()), sha, plate, slice_stats.VERSION))
        history.stats_dirty = True
        history.match_revision += 1
    return True

def inventory(items):
    files = []
    for item in items:
        if not 0 < item["size"] <= jobs.LIMIT or item.get("project"):
            continue
        uses = item["uses"]
        names = []
        indexes = set()
        for use in uses:
            for name in (use.get("original"), use["filename"]):
                if isinstance(name, str) and name.lower().endswith(".3mf") and name not in names:
                    names.append(name[:256])
            indexes.update(shared_files.plates(use))
        if names and indexes:
            files.append(dict(sha256=item["sha256"], name=names[0], aliases=names[1:5],
                              plates=sorted(indexes), size=item["size"]))
    return files


class Matcher:
    def __init__(self, plugins, history):
        self.plugins, self.history = plugins, history
        self.files = plugins.room.files
        self.gate = asyncio.Lock()
        self.preview = None
        self.next_scan = 0
        self.revision = None
        self.queue = []
        self.notes = {}
        self.next_remote = 0
        self.scanned_peers = set()

    def printers(self):
        return {p.info["id"]: p for p in self.files.service.printers if reprint.capable(p)}

    def pending(self):
        return missing(self.history, {k: canon(runtime(p).model) for k, p in self.printers().items()})

    def check(self, run, printer, valid):
        return (printer is not None and valid() and self.printers().get(run.row["device"]) is printer
                and canon(runtime(printer).model) == run.model)

    async def index(self, direct):
        staged = self.files.service.uploads.staged_files()
        items = await asyncio.to_thread(self.history.files, {}, staged, describe=False)
        partial = False
        if not direct:
            items, _, partial = await self.files.merged(items)
        return inventory(await asyncio.to_thread(visible, self.history, items)), partial

    async def fetch(self, run, sha, *, direct=False, automatic=False):
        room = self.plugins.room
        # Owned originals include queue bytes and recovered slice_files with
        # no other archive reference. Checking one digest never scans ZIPs.
        doc = await self.files.local(sha, owned=True)
        if doc:
            return doc[0], doc[1], lambda: True
        if not direct:
            if replicas := getattr(room, "replication", None):
                replica = await asyncio.to_thread(replicas.store.original, sha)
                if replica:
                    return *replica, lambda: True
            hit = await asyncio.to_thread(self.files.cache.get, sha, run.plate or 1, "download")
            if hit:
                meta, data = hit
                return data, meta["uses"][0]["filename"], lambda: True
            # Index refresh is bounded even if many old jobs have lost files.
            connected = {pk for pk in room.links if room.connected(pk)}
            if automatic and connected and (connected != self.scanned_peers or time.monotonic() >= self.next_remote):
                self.next_remote = time.monotonic() + 60
                self.scanned_peers = connected
                await self.index(False)
            for source in self.files.sources.get(sha, []):
                if not self.files.connected(source):
                    continue
                try:
                    res = await self.files.asset(sha, run.plate or 1, "download", direct=source)
                    return res.body, source.use["filename"], lambda: self.files.connected(source)
                except HTTPException:
                    continue
        raise HTTPException(404, "原件尚未入库或来源离线")

    async def auto(self, run):
        if not run.automatic:
            return False
        printer = self.printers().get(run.row["device"])
        if not printer:
            return False
        data, name, valid = await self.fetch(run, run.digest, automatic=True)
        doc = await asyncio.to_thread(inspect, run, printer, data, name, run.digest)
        if not run.plate and len(doc.plates) != 1:
            raise HTTPException(409, "原件有多个打印盘，请确认盘号")
        return await asyncio.to_thread(link, self.history, run, doc, run.plate or doc.plates[0],
                                       automatic=True, authorized=lambda: self.check(run, printer, valid)
                                       and not self.plugins.archive_busy())

    async def maintain(self):
        # One archive per turn. Back off idle scans; an ingestion or a new
        # confirmed run invalidates the scan without waiting for the timer.
        if self.history.error or self.gate.locked() or not self.plugins.idle(archive=True):
            return
        room = self.plugins.room
        revision = (self.history.match_revision, tuple(k for k in room.links if room.connected(k)),
                    tuple(doc.sha256 for doc, _ in self.files.service.uploads.items.values()))
        async with self.gate:
            try:
                if revision != self.revision or time.monotonic() >= self.next_scan and not self.queue:
                    pending = await asyncio.to_thread(self.pending)
                    self.revision, self.next_scan = revision, time.monotonic() + 60
                    self.notes = {r.revision: self.notes.get(r.revision, "") for r in pending}
                    # A successful attachment must not starve later candidates.
                    fresh = {r.revision: r for r in pending if r.automatic}
                    self.queue = [fresh.pop(r.revision) for r in self.queue if r.revision in fresh]
                    self.queue.extend(fresh.values())
                if self.queue:
                    run = self.queue.pop(0)
                    try:
                        await self.auto(run)
                    except HTTPException as exc:
                        self.notes[run.revision] = str(exc.detail)[:160]
            except (*BROKEN, RuntimeError, sqlite3.Error) as exc:
                LOG.warning("Cannot match archived plate: %s", type(exc).__name__)

    async def review(self, record, revision, sha=None, raw=None, name=None, *, owner, valid):
        if (not shared_files.number(record) or not isinstance(revision, str)
                or not mesh.KEY.fullmatch(revision)
                or (raw is None and (not isinstance(sha, str) or not mesh.KEY.fullmatch(sha)))):
            raise HTTPException(400, "请选择历史任务与原切片")
        rows = await asyncio.to_thread(self.pending)
        run = next((r for r in rows if r.row["id"] == record and r.revision == revision), None)
        if not run:
            raise HTTPException(409, STALE)
        if run.conflict:
            raise HTTPException(409, run.conflict)
        printer = self.printers().get(run.row["device"])
        source = lambda: True
        if raw is None:
            check_run(run, sha)
            raw, name, source = await self.fetch(run, sha, direct=owner != ("local",))
        if not self.check(run, printer, valid):
            raise HTTPException(409, STALE)
        doc = await asyncio.to_thread(inspect, run, printer, raw, name, sha)
        if not source() or not self.check(run, printer, valid):
            raise HTTPException(409, STALE)
        # Keep a separate short-lived preview; it is never a reprint upload,
        # a queue item or a clearance ticket. Bound RAM on low-end collectors.
        token = secrets.token_urlsafe(24)
        self.preview = (token, owner, run, doc, time.monotonic() + 180, source)
        asyncio.get_running_loop().call_later(180, self.expire, token)
        return dict(token=token, name=doc.upload_info["original"], model=run.model,
                    sha256=doc.sha256, plates=[run.plate] if run.plate else doc.plates)

    def expire(self, token):
        if self.preview and self.preview[0] == token:
            self.preview = None

    async def confirm(self, data, owner, valid):
        if (set(data) != {"token", "sha256", "record", "revision", "plate", "confirm"}
                or data["confirm"] is not True or not shared_files.number(data["record"])
                or not shared_files.number(data["plate"], 9999)):
            raise HTTPException(400, "请核对任务、原件和盘号后确认")
        if not self.preview:
            raise HTTPException(409, STALE)
        token, origin, run, doc, until, source = self.preview
        if (token != data["token"] or origin != owner or run.row["id"] != data["record"]
                or run.revision != data["revision"] or doc.sha256 != data["sha256"]):
            raise HTTPException(409, STALE)

        def authorized():
            return (time.monotonic() < until and source() and self.check(run, doc.printer, valid))

        if not authorized():
            raise HTTPException(409, STALE)
        changed = await asyncio.to_thread(link, self.history, run, doc, data["plate"], authorized=authorized)
        return dict(linked=True, changed=changed, record=data["record"], sha256=doc.sha256, plate=data["plate"])

    def install(self, admin):
        from urllib.parse import unquote

        def owner(req):
            if req.scope.get("labtender.mcp"):
                raise HTTPException(403)
            return self.plugins.owner(req)

        @admin.get(BASE)
        async def listing(req: Request):
            key = owner(req)
            remote = key != ("local",)
            try:
                runs = await asyncio.to_thread(self.pending)
                items, partial = await self.index(remote) if runs else ([], False)
                if owner(req) != key:
                    raise HTTPException(403)
                peers = []
                if not remote:
                    peers = [dict(node=v["node"], name=(self.plugins.room.details.get(pk) or {}).get("name")
                                  or v["name"]) for pk, v in self.plugins.room.links.items()
                             if pk in self.plugins.center_peers and self.plugins.room.connected(pk)]
                return dict(files=items, partial=partial, peers=peers,
                            rows=[dict(**run.public(), note=self.notes.get(run.revision, "")) for run in runs])
            except (*BROKEN, sqlite3.Error):
                raise HTTPException(503, "暂时无法读取历史记录") from None

        @admin.post(BASE + "/{operation}")
        async def action(req: Request, operation: str):
            key = owner(req)
            if operation not in ("inspect", "upload", "confirm"):
                raise HTTPException(404)
            if self.gate.locked():
                raise HTTPException(409, "正在核对其他切片，请稍后重试")
            def valid():
                return key == owner(req)
            async with self.gate:
                try:
                    if operation == "upload":
                        q = req.query_params
                        if (set(q) != {"record", "revision"} or len(q.multi_items()) != 2
                                or not re.fullmatch("[1-9][0-9]{0,18}", q["record"])):
                            raise HTTPException(400, "请重新选择任务")
                        raw = await new_jobs.read_upload(req, jobs.LIMIT)
                        name = unquote(req.headers.get("x-labtender-filename", ""), errors="strict")
                        return await self.review(int(q["record"]), q["revision"], raw=raw,
                                                 name=name, owner=key, valid=valid)
                    data = await mesh.settings_body(req, limit=1024)
                    if operation == "confirm":
                        return await self.confirm(data, key, valid)
                    if set(data) != {"record", "revision", "sha256"}:
                        raise HTTPException(400)
                    return await self.review(data["record"], data["revision"], data["sha256"],
                                             owner=key, valid=valid)
                except sqlite3.Error:
                    raise HTTPException(503, "历史数据库暂不可用，请刷新确认关联状态") from None
                except BROKEN:
                    raise HTTPException(400, "无法核对原切片") from None
