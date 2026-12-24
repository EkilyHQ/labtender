"""Opt-in studio bed photos. Legacy captures stay private unless explicitly migrated. A sample or a label never grants print authority."""

import asyncio
import base64
import io
import hashlib
import json
import re
import logging
import os
import secrets
import sqlite3
import subprocess
import time
from contextlib import asynccontextmanager, closing, contextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from PIL import Image

from device_support import configured
from telemetry import fresh_sample, fresh_telemetry

GUIDANCE = "请本人确认打印板已装好，旧件、擦料塔和残丝都已移除，并核对板型、喷嘴和耗材槽位。"
TTL = 90
LIMIT = 500
RETENTION = 30 * 86400
POLICY = "studio-v1"
ITEM_ID = re.compile("[a-f0-9]{32}")
ACTIONS = ("trash", "restore", "exclude", "include", "purge")


def epoch(device):
    return device.get("bed_photo_opt_in") if device.get("bed_photo_policy") == POLICY else None


def select_samples(db, *, shared=False, device=None, active=False):
    # No blob access. Rows from pre-studio installations have no companion
    # row until explicitly migrated. Re-enrolment alone does not share them.
    filters, params = [], []
    if shared:
        filters.append("i.shared=1")
    if active:
        filters.append("coalesce(i.trashed,0)=0 AND coalesce(i.excluded,0)=0")
    if device:
        filters.append("s.device=?")
        params.append(device)
    condition = " WHERE " + " AND ".join(filters) if filters else ""
    rows = db.execute("""SELECT s.id,s.device,s.captured,s.source,s.origin,s.plate,s.bed,s.label,s.labeled,
        i.digest AS sha256,coalesce(i.shared,0) AS shared,coalesce(i.excluded,0) AS excluded,
        coalesce(i.trashed,0) AS trashed,coalesce(i.revision,0) AS revision,
        coalesce(i.printer,s.device) AS printer,coalesce(i.task,'{}') AS task,
        coalesce(i.history,'[]') AS history FROM samples s LEFT JOIN sample_info i USING(id)"""
        + condition + " ORDER BY s.captured DESC,s.id", params)
    result = []
    for row in rows:
        item = dict(row)
        for field in ("shared", "excluded"):
            item[field] = bool(item[field])
        for field in ("history", "task"):
            item[field] = json.loads(item[field])
        if not item["history"] and item["label"] in LABELS and item["labeled"] is not None:
            item["history"] = [dict(label=item["label"], at=item["labeled"], actor="本机")]
        result.append(item)
    return result


def dump_shared(db):
    return dict(items=select_samples(db, shared=True),
                purged=dict(db.execute("SELECT id,stamp FROM sample_tombstones ORDER BY id")))


def forget(db, key, shared):
    if shared:
        db.execute("INSERT OR IGNORE INTO sample_tombstones VALUES(?,?)", (key, int(time.time())))
    db.execute("DELETE FROM sample_info WHERE id=?", (key,))
    db.execute("DELETE FROM samples WHERE id=?", (key,))


def restore_samples(db, data, image):
    # Recovery only: metadata and bytes are bound to a content digest, never
    # the original device connection, credentials, job or open print ticket.
    for row in data["items"]:
        if row["id"] in data["purged"]:
            continue
        db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (*[row[k] for k in ("id","device","captured","source","origin","plate","bed","label","labeled")],
                    image(row["sha256"])))
        db.execute("INSERT INTO sample_info VALUES (?,?,?,?,?,?,?,?,?)",
                   (row["id"], row["sha256"], 1, row["excluded"], row["trashed"], row["revision"],
                    row["printer"], json.dumps(row["task"]), json.dumps(row["history"])))
    db.executemany("INSERT INTO sample_tombstones VALUES(?,?)", data["purged"].items())

LABELS = ("clear", "occupied", "uncertain")
EXPIRED = "打印板核对已失效，请重新核对"
NOT_SAVED = "清床照片未保存，请检查本机存储空间和标注记录"


class DarkFrame(ValueError):
    """Almost the entire image is black, even allowing for sensor noise."""


def jpeg(raw):
    # Re-encode pixels only. Do not persist camera metadata or unbounded inputs.
    with Image.open(io.BytesIO(raw), formats=("JPEG",)) as image:
        if image.width * image.height > 12_000_000:
            raise ValueError("image too large")
        image.thumbnail((1024, 1024))
        luma = image.convert("L").resize((64, 64), Image.Resampling.BOX)
        if sum(luma.histogram()[20:]) < 41:
            raise DarkFrame
        output = io.BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=85)
        if output.tell() > 320 * 1024:
            raise ValueError("image too large")
        return output.getvalue()


def data_url(image):
    return "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")


LIGHT_WAIT = 3.0
EXPOSURE = 1.0


async def wait_lit(printer, owner, seconds):
    deadline = time.monotonic() + seconds
    while printer.photo_light_state(owner) == "off" and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    return printer.photo_light_state(owner) == "on"


async def restore_light(printer, owner):
    # Even a cancelled capture may still be waiting for the first lamp report.
    try:
        if not await wait_lit(printer, owner, 1.5):
            if printer.photo_light_state(owner) == "off":
                logging.warning("Bed light: switch-on not confirmed")
            return
        # Respect the same one-second command cooldown as the manual switch.
        await asyncio.sleep(printer.light_delay())
        if printer.photo_light(owner, False):
            deadline = time.monotonic() + 1.5
            while printer.photo_light_state(owner) == "on" and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
        if printer.photo_light_state(owner) == "on":
            logging.warning("Bed light: switch-off not confirmed")
    except (OSError, RuntimeError, ValueError):
        logging.warning("Bed light: restore failed")


@asynccontextmanager
async def illuminated(printer):
    # Capturing a frame is a read. Do not let it implicitly acquire
    # write access to the lamp on any shared execution path.
    if getattr(printer, "studio_guarded", False) or not hasattr(printer, "photo_light"):
        yield
        return
    owner = object()
    delay = printer.light_delay()
    if delay:
        await asyncio.sleep(delay)
    try:
        switched = printer.photo_light(owner, True)
    except (OSError, RuntimeError, ValueError):
        switched = False
    try:
        if switched:
            if not await wait_lit(printer, owner, LIGHT_WAIT):
                raise OSError("No light confirmation")
            await asyncio.sleep(EXPOSURE)
        yield
    finally:
        if switched:
            cleanup = asyncio.create_task(restore_light(printer, owner))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise


@dataclass
class Check:
    expires: float
    key: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    image: bytes | None = field(default=None, repr=False)
    captured: float | None = None

    def valid(self, key):
        return self.key == key and time.monotonic() < self.expires

    async def capture(self, printer):
        self.image = self.captured = None
        camera = getattr(printer, "camera", None)
        if camera is None:
            return
        try:
            async with asyncio.timeout(12), illuminated(printer):
                for attempt in range(2):
                    started, tick = time.time(), time.monotonic()
                    raw, stamp = await camera.fresh()
                    if not started <= stamp <= time.time():
                        return
                    try:
                        image = await asyncio.to_thread(jpeg, raw)
                    except DarkFrame:
                        if attempt:
                            return
                        await asyncio.sleep(0.5)
                        continue
                    if not fresh_sample(stamp, tick, 12):
                        return
                    self.image, self.captured = image, stamp
                    return
        except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
            # A missing picture requires a physical check. Never fall back to a cached still.
            pass

    def describe(self, saving, mcp):
        seconds = int(self.expires - time.monotonic())
        if seconds <= 0:
            raise HTTPException(409, EXPIRED)
        result = dict(check=self.key, expiresIn=seconds, saving=saving, capturedAt=self.captured)
        if self.image and not mcp:
            result["image"] = data_url(self.image)
        return result


class Photos:
    def __init__(self, home, config):
        self.path = home / "bed-samples.sqlite3" if home else None
        self.config = config
        self.capturing = set()
        self.exposures = {}
        self.room = None

    def changed(self):
        sync = getattr(self.room, "replication", None)
        if sync:
            sync.invalidate()

    async def capture(self, printer, check):
        device = printer.info["id"]
        if device in self.capturing:
            raise HTTPException(409, "正在核对同一台打印机，请稍后再试")
        self.capturing.add(device)
        try:
            async with self.exposures.setdefault(device, asyncio.Lock()):
                if check.valid(check.key):
                    await check.capture(printer)
        finally:
            self.capturing.discard(device)

    def consent(self, printer):
        # The epoch changes across off -> on, preventing retroactive collection.
        for row in configured(self.config):
            if row["id"] == printer.info["id"] and row.get("serial") == printer.client.serial:
                return epoch(row)
        return None

    @contextmanager
    def database(self, create=False):
        if not self.path or (not create and not self.path.exists()):
            yield None
            return
        if create:
            os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete = ON")
            db.execute("""CREATE TABLE IF NOT EXISTS samples (
                id TEXT PRIMARY KEY, device TEXT NOT NULL, captured REAL NOT NULL,
                source TEXT NOT NULL, origin TEXT NOT NULL, plate INTEGER, bed TEXT,
                label TEXT NOT NULL, labeled REAL, image BLOB NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS device_time ON samples(device, captured DESC)")
            db.execute("""CREATE TABLE IF NOT EXISTS sample_info (
                id TEXT PRIMARY KEY, digest TEXT, shared INTEGER NOT NULL, excluded INTEGER NOT NULL,
                trashed INTEGER NOT NULL, revision INTEGER NOT NULL, printer TEXT NOT NULL,
                task TEXT NOT NULL, history TEXT NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS sample_tombstones(id TEXT PRIMARY KEY, stamp INTEGER NOT NULL)")
            yield db

    def tombstones(self):
        with self.database() as db:
            return dict(db.execute("SELECT id,stamp FROM sample_tombstones")) if db is not None else {}

    def reconcile(self, tombstones):
        # A recovered source can learn about previously deleted studio photos
        # from its own verified replicas, never from another node's dataset.
        if not tombstones:
            return False
        with self.database(create=True) as db:
            db.execute("BEGIN IMMEDIATE")
            known = dict(db.execute("SELECT id,stamp FROM sample_tombstones"))
            unknown = tombstones.keys() - known.keys()
            for key in unknown:
                row = db.execute("SELECT shared FROM sample_info WHERE id=?", (key,)).fetchone()
                if row and row[0]:
                    forget(db, key, False)
                db.execute("INSERT OR IGNORE INTO sample_tombstones VALUES(?,?)", (key, tombstones[key]))
        return bool(unknown)

    def expire(self):
        with self.database() as db:
            if db is None:
                return
            keys = db.execute("SELECT id FROM sample_info WHERE trashed>0 AND trashed<=?",
                              (int(time.time()) - RETENTION,)).fetchall()
            if not keys:
                return
            db.execute("BEGIN IMMEDIATE")
            for key, in keys:
                row = db.execute("SELECT shared FROM sample_info WHERE id=? AND trashed>0 AND trashed<=?",
                                 (key, int(time.time()) - RETENTION)).fetchone()
                if row:
                    forget(db, key, row[0])
        self.changed()

    def auto_space(self, device):
        with self.database() as db:
            if db is None:
                return LIMIT > 50
            count = db.execute("SELECT count(*) FROM samples WHERE device=?", (device,)).fetchone()[0]
            return count < LIMIT - 50

    def add(self, device, check, label, source, origin, plate, bed, task=None):
        with self.database(create=True) as db:
            if db is None:
                raise OSError("no local storage")
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT count(*) FROM samples WHERE device=?", (device,)).fetchone()[0]
            if source == "auto" and count >= LIMIT - 50:
                return "保留手动采集空间"
            if count >= LIMIT:
                return f"清床照片已达 {LIMIT} 张上限，本次未保存。请先整理标注记录"
            key = secrets.token_hex(16)
            row = next((d for d in configured(self.config) if d["id"] == device), {})
            labeled = time.time() if label in LABELS else None
            changes = [dict(at=labeled, label=label, actor="本机")] if labeled else []
            db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (key, device, check.captured, source, origin, plate, bed, label, labeled, check.image))
            db.execute("INSERT INTO sample_info VALUES (?,?,?,?,?,?,?,?,?)",
                       (key, hashlib.sha256(check.image).hexdigest(), int(bool(epoch(row))), 0, 0, 0,
                        row.get("name", device), json.dumps(task or {}), json.dumps(changes)))
        self.changed()
        return None

    def list(self, device):
        with self.database() as db:
            return select_samples(db, device=device, active=True) if db is not None else []

    def catalog(self, shared=False):
        self.expire()
        with self.database() as db:
            if db is None:
                return dict(items=[], purged={})
            db.execute("BEGIN")
            if shared:
                return dump_shared(db)
            return dict(items=select_samples(db), purged=dict(db.execute("SELECT id,stamp FROM sample_tombstones")))

    def raw(self, key, *, device=None, shared=False, active=False):
        with self.database() as db:
            if db is not None:
                row = db.execute("""SELECT s.device,i.shared,i.trashed,i.excluded,s.image FROM samples s
                                    LEFT JOIN sample_info i USING(id) WHERE s.id=?""", (key,)).fetchone()
                if (row and (not device or device == row[0]) and (not shared or row[1])
                        and not (row[2] and row[2] + RETENTION <= time.time())
                        and not (active and (row[2] or row[3]))):
                    return row[4]
        raise HTTPException(404, "照片已移除，请刷新记录")

    def photo(self, device, key):
        return data_url(self.raw(key, device=device, active=True))

    def project(self, records):
        """Apply certified edits to local originals only. Never import a remote photo."""
        if not records:
            return
        updated = False
        with self.database() as db:
            if db is None:
                return
            rows = db.execute("SELECT id,digest,revision FROM sample_info WHERE shared=1").fetchall()
            for key, sha, rev in rows:
                record = records.get(key)
                if not record or record.get("type") == "trash":
                    # A historical deletion hides stale records from the
                    # workspace. Without the original hash it must never be
                    # applied as a destructive operation to a local image.
                    continue
                item = record["value"]
                if item["sha256"] != sha or (not record["deleted"] and rev >= item["revision"]):
                    continue
                if not updated:
                    db.execute("BEGIN IMMEDIATE")
                    updated = True
                current = db.execute("SELECT shared,digest,revision FROM sample_info WHERE id=?", (key,)).fetchone()
                if not current or not current[0] or current[1] != sha or current[2] != rev:
                    continue
                if record["deleted"]:
                    forget(db, key, True)
                else:
                    db.execute("UPDATE samples SET label=?,labeled=? WHERE id=?",
                               (item["label"], item["labeled"], key))
                    db.execute("""UPDATE sample_info SET history=?,revision=?,excluded=?,trashed=?
                                  WHERE id=?""", (json.dumps(item["history"]), item["revision"],
                                                   int(item["excluded"]), item["trashed"], key))
        if updated:
            self.changed()

    def edit_many(self, changes, action, actor, *, shared=False, device=None):
        if (action not in (*LABELS, *ACTIONS) or not isinstance(changes, list) or not 1 <= len(changes) <= 100
                or any(not isinstance(change, dict) or change.keys() != {"id", "revision"}
                       or not isinstance(change["id"], str) or not ITEM_ID.fullmatch(change["id"])
                       or type(change["revision"]) is not int or change["revision"] < 0 for change in changes)
                or len({c["id"] for c in changes}) != len(changes)):
            raise HTTPException(400, "请一次选择 1 至 100 张照片")
        with self.database() as db:
            if db is None:
                raise HTTPException(404, "照片已移除，请刷新记录")
            db.execute("BEGIN IMMEDIATE")
            for change in changes:
                key = change["id"]
                row = db.execute("""SELECT s.device,s.label,s.labeled,i.shared,i.revision,i.excluded,
                    i.trashed,i.history FROM samples s LEFT JOIN sample_info i USING(id) WHERE s.id=?""",
                    (key,)).fetchone()
                if not row or (device and row[0] != device) or (shared and not row["shared"]):
                    raise HTTPException(404, "照片已移除，请刷新记录")
                if (row["revision"] or 0) != change["revision"]:
                    raise HTTPException(409, "照片已由其他成员更新，请刷新后核对")
                if bool(row["trashed"]) != (action in ("purge", "restore")):
                    raise HTTPException(409, "回收站状态已变化，请刷新")
                if action == "purge":
                    forget(db, key, row["shared"])
                    continue
                if row["trashed"] and row["trashed"] + RETENTION <= time.time():
                    raise HTTPException(409, "已超过回收站保留期，请刷新")
                old = json.loads(row["history"]) if row["history"] else []
                if not old and row["labeled"] is not None and row["label"] in LABELS:
                    old.append(dict(label=row["label"], at=row["labeled"], actor="本机"))
                if row["revision"] is None:
                    db.execute("INSERT INTO sample_info VALUES (?,NULL,0,0,0,0,?,'{}',?)",
                               (key, row[0], json.dumps(old)))
                if action in LABELS:
                    if row["excluded"]:
                        raise HTTPException(409, "请先将照片加入数据集")
                    history = old
                    stamp = time.time()
                    history.append(dict(at=stamp, label=action, actor=actor))
                    db.execute("UPDATE samples SET label=?, labeled=? WHERE id=?", (action, stamp, key))
                    db.execute("UPDATE sample_info SET history=? WHERE id=?", (json.dumps(history), key))
                elif action in ("exclude", "include"):
                    db.execute("UPDATE sample_info SET excluded=? WHERE id=?", (action == "exclude", key))
                else:
                    db.execute("UPDATE sample_info SET trashed=? WHERE id=?",
                               (int(time.time()) if action == "trash" else 0, key))
                db.execute("UPDATE sample_info SET revision=revision+1 WHERE id=?", (key,))
        self.changed()

    def remove_device(self, device, confirmed, save_config):
        with self.database() as db:
            if db is not None:
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute("SELECT id FROM samples WHERE device=?", (device,)).fetchall()
                if rows and not confirmed:
                    raise HTTPException(409, "此设备仍有清床照片，请刷新设置并确认移除")
                for key, in rows:
                    db.execute("INSERT OR IGNORE INTO sample_info VALUES (?,NULL,0,0,0,0,?,'{}','[]')",
                               (key, device))
                    db.execute("UPDATE sample_info SET trashed=?,revision=revision+1 WHERE id=? AND trashed=0",
                               (int(time.time()), key))
            save_config()
        self.changed()


# Only actual observed print runs arm the short post-print window.
POST_PRINT = ((15, "ended"), (180, "after3"), (900, "after15"))
ENDED = {"FINISH", "FAILED", "CANCELLED", "CANCELED", "IDLE"}


@dataclass
class SamplingPlan:
    identity: tuple
    sampled: bool = False
    ended: float | None = None
    next_index: int = 0

    def due(self, state, layer, now):
        if state == "RUNNING":
            if not self.sampled and layer is not None and layer >= 3:
                self.sampled = True
                return "printing"
        elif state in ENDED:
            if self.ended is None:
                self.ended = now
            # Never burst through missed slots after a stall.
            origin = None
            while self.next_index < len(POST_PRINT):
                delay, name = POST_PRINT[self.next_index]
                if now - self.ended < delay:
                    break
                self.next_index += 1
                if now - self.ended < delay + 30:
                    origin = name
            return origin


class Sampler:
    def __init__(self, photos, printers, lock):
        self.photos, self.printers, self.lock = photos, printers, lock
        self.plans = {}
        self.tasks = {}

    def observe(self, printer, row):
        device = row["id"]
        epoch = self.photos.consent(printer)
        state = row["state"]
        if (not epoch or not row["online"] or row.get("calibration")
                or not printer.client.verified or not printer.camera
                or state not in ENDED | {"RUNNING", "PAUSE"}):
            self.plans.pop(device, None)
            return
        identity = (printer, epoch, printer.job_generation)
        plan = self.plans.get(device)
        if not plan or plan.identity != identity or (plan.ended is not None and state not in ENDED):
            self.plans.pop(device, None)
            if state != "RUNNING":
                return
            plan = self.plans[device] = SamplingPlan(identity)
        origin = plan.due(state, row.get("layer"), time.monotonic())
        if origin and device not in self.tasks:
            self.tasks[device] = asyncio.create_task(self.collect(device, plan, origin))

    def valid(self, device, plan, origin):
        p, epoch, generation = plan.identity
        if (self.plans.get(device) is not plan or p not in self.printers
                or self.photos.consent(p) != epoch):
            return False
        with p.lock:
            state = p.data.get("gcode_state")
            return (p.connected and p.client.verified and p.job_generation == generation
                    and fresh_telemetry(p)
                    and (state == "RUNNING" if origin == "printing" else state in ENDED))

    async def collect(self, device, plan, origin):
        printer = plan.identity[0]
        try:
            if not await asyncio.to_thread(self.photos.auto_space, device):
                return
            if not self.valid(device, plan, origin) or device in self.photos.capturing:
                return
            # Serialize the full lighting cycle, including restoration, with manual photos.
            shot = Check(time.monotonic() + TTL)
            async with self.photos.exposures.setdefault(device, asyncio.Lock()):
                if not self.valid(device, plan, origin) or device in self.photos.capturing:
                    return
                await shot.capture(printer)
            if not shot.image:
                return
            async with self.lock:
                if self.valid(device, plan, origin):
                    await asyncio.to_thread(self.photos.add, device, shot, "pending",
                                            "auto", origin, None, None)
        except Exception as exc:
            logging.warning("Bed sampling skipped: %s", type(exc).__name__)
        finally:
            self.tasks.pop(device, None)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def register(admin, photos, printers, lock, body):
    async def collect(device):
        p = next((p for p in printers if p.info["id"] == device), None)
        if not p or not getattr(p, "camera", None):
            raise HTTPException(409, "请先启用此设备并连接相机")
        epoch = photos.consent(p)
        if not epoch:
            raise HTTPException(409, "请先开启此设备的清床照片留存并保存配置")
        if not p.connected or not p.client.verified:
            raise HTTPException(409, "设备离线，无法拍摄")
        # Manual photos never create a task or a print confirmation.
        shot = Check(time.monotonic() + TTL)
        await photos.capture(p, shot)
        if not shot.image:
            raise HTTPException(409, "未取得新画面，没有保存照片")
        async with lock:
            if p not in printers or photos.consent(p) != epoch:
                raise HTTPException(409, "设备或留存设置已变化，没有保存照片")
            warning = await asyncio.to_thread(photos.add, device, shot, "pending", "web",
                                              "manual", None, None)
            if warning:
                raise HTTPException(409, warning)

    # Single-device UI. Keep images out of public snapshots, URLs and MCP.
    @admin.post("/manage/bed/{action}")
    async def samples(req: Request, action: str):
        if req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        fields = {"list": {"device"}, "capture": {"device"}, "photo": {"device", "id"},
                  "edit": {"device", "id", "label", "revision"}}
        if action not in fields:
            raise HTTPException(404)
        data = await body(req, fields[action])
        device, key, label = data["device"], data.get("id"), data.get("label")
        if (not isinstance(device, str)
                or (action in ("photo", "edit") and (not isinstance(key, str) or len(key) != 32))
                or (action == "edit" and label not in (*LABELS, "delete"))):
            raise HTTPException(400, "清床标注格式有误")
        try:
            if action == "capture":
                await collect(device)
            async with lock:
                if not any(row["id"] == device and row.get("serial") for row in configured(photos.config)):
                    raise HTTPException(404, "找不到目标设备")
                dataset = getattr(photos, "dataset", None)
                if dataset:
                    await dataset.project()
                if action == "photo":
                    return {"image": await asyncio.to_thread(photos.photo, device, key)}
                if action == "edit":
                    edits = [dict(id=key, revision=data["revision"])]
                    value = "trash" if label == "delete" else label
                    if dataset and not any(r["id"] == key for r in await asyncio.to_thread(photos.list, device)):
                        raise HTTPException(404, "照片已移除")
                    if not dataset or not await dataset.certified(dataset.node, edits, value):
                        await asyncio.to_thread(photos.edit_many, edits, value, "本机", device=device)
                return {"items": await asyncio.to_thread(photos.list, device), "limit": LIMIT}
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "无法读写本机清床照片") from None
