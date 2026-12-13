"""Private, opt-in bed photos. A sample or a label never grants print authority."""

import asyncio
import base64
import io
import logging
import os
import secrets
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException, Request
from PIL import Image

GUIDANCE = "请本人确认打印板已装好，旧件、擦料塔和残丝都已移除，并核对板型、喷嘴和耗材槽位。"
TTL = 90
LIMIT = 500
LABELS = ("clear", "occupied", "uncertain")
EXPIRED = "打印板核对已失效，请重新核对"
NOT_SAVED = "清床照片未保存，请检查本机存储空间和标注记录"


def jpeg(raw):
    # Re-encode pixels only. Do not persist camera metadata or unbounded inputs.
    with Image.open(io.BytesIO(raw), formats=("JPEG",)) as image:
        if image.width * image.height > 12_000_000:
            raise ValueError("image too large")
        image.thumbnail((1024, 1024))
        output = io.BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=85)
        if output.tell() > 320 * 1024:
            raise ValueError("image too large")
        return output.getvalue()


def data_url(image):
    return "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")


@dataclass
class Check:
    expires: float
    key: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    image: bytes | None = field(default=None, repr=False)
    captured: float | None = None

    def valid(self, key):
        return self.key == key and time.monotonic() < self.expires

    async def capture(self, printer):
        camera = getattr(printer, "camera", None)
        if camera is None:
            return
        try:
            async with asyncio.timeout(12):
                started = time.time()
                raw, stamp = await camera.fresh()
                if started <= stamp <= time.time():
                    self.image = await asyncio.to_thread(jpeg, raw)
                    self.captured = stamp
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

    async def capture(self, printer, check):
        device = printer.info["id"]
        if device in self.capturing:
            raise HTTPException(409, "正在核对同一台打印机，请稍后再试")
        self.capturing.add(device)
        try:
            await check.capture(printer)
        finally:
            self.capturing.discard(device)

    def consent(self, printer):
        # The epoch changes across off -> on, preventing retroactive collection.
        for row in self.config["devices"]:
            if row["id"] == printer.info["id"] and row.get("serial") == printer.client.serial:
                return row.get("bed_photo_opt_in")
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
            yield db

    def auto_space(self, device):
        with self.database() as db:
            if db is None:
                return LIMIT > 50
            count = db.execute("SELECT count(*) FROM samples WHERE device=?", (device,)).fetchone()[0]
            return count < LIMIT - 50

    def add(self, device, check, label, source, origin, plate, bed):
        with self.database(create=True) as db:
            if db is None:
                raise OSError("no local storage")
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT count(*) FROM samples WHERE device=?", (device,)).fetchone()[0]
            if source == "auto" and count >= LIMIT - 50:
                return "保留手动采集空间"
            if count >= LIMIT:
                return f"清床照片已达 {LIMIT} 张上限，本次未保存。请先整理标注记录"
            db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (secrets.token_hex(16), device, check.captured, source, origin, plate, bed,
                        label, time.time() if label in LABELS else None, check.image))
        return None

    def list(self, device):
        with self.database() as db:
            if db is None:
                return []
            return [dict(row) for row in db.execute(
                """SELECT id, captured, source, origin, plate, bed, label, labeled
                   FROM samples WHERE device=? ORDER BY captured DESC""", (device,))]

    def photo(self, device, key):
        with self.database() as db:
            if db is not None:
                row = db.execute("SELECT image FROM samples WHERE device=? AND id=?", (device, key)).fetchone()
                if row:
                    return data_url(row[0])
        raise HTTPException(404, "照片已移除，请刷新记录")

    def edit(self, device, key, label):
        with self.database() as db:
            if db is not None:
                if label == "delete":
                    result = db.execute("DELETE FROM samples WHERE device=? AND id=?", (device, key))
                else:
                    result = db.execute("UPDATE samples SET label=?, labeled=? WHERE device=? AND id=?",
                                        (label, time.time(), device, key))
                if result.rowcount:
                    return
        raise HTTPException(404, "照片已移除，请刷新记录")

    def remove_device(self, device, confirmed, save_config):
        with self.database() as db:
            if db is not None:
                if confirmed:
                    db.execute("DELETE FROM samples WHERE device=?", (device,))
                elif db.execute("SELECT 1 FROM samples WHERE device=? LIMIT 1", (device,)).fetchone():
                    raise HTTPException(409, "此设备仍有清床照片，请刷新设置并确认移除")
            # A failed config write must roll back any SQL deletion.
            save_config()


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
                    and time.time() - p.updated < 45
                    and (state == "RUNNING" if origin == "printing" else state in ENDED))

    async def collect(self, device, plan, origin):
        printer = plan.identity[0]
        try:
            if not await asyncio.to_thread(self.photos.auto_space, device):
                return
            if not self.valid(device, plan, origin) or device in self.photos.capturing:
                return
            # Camera.fresh serializes access. Never reserve the manual check slot.
            shot = Check(time.monotonic() + TTL)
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
        # No task, print token, light change or device command.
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

    # POST only. Keep images out of public snapshots, the file library, URLs and MCP.
    @admin.post("/manage/bed/{action}")
    async def samples(req: Request, action: str):
        if req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        fields = {"list": {"device"}, "capture": {"device"}, "photo": {"device", "id"},
                  "edit": {"device", "id", "label"}}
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
                if not any(row["id"] == device and row.get("serial") for row in photos.config["devices"]):
                    raise HTTPException(404, "找不到目标设备")
                if action == "photo":
                    return {"image": await asyncio.to_thread(photos.photo, device, key)}
                if action == "edit":
                    await asyncio.to_thread(photos.edit, device, key, label)
                return {"items": await asyncio.to_thread(photos.list, device), "limit": LIMIT}
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "无法读写本机清床照片") from None
