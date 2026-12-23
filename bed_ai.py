"""Local model registry and review-only assistance. Does not own a print ticket."""

import asyncio
import os
import sqlite3
import time
from contextlib import closing, contextmanager

from fastapi import HTTPException, Request

import bed_check
import bed_model as model
import compute
import shared_devices
from device_support import configured

API = "/manage/bed-ai"
KEEP = 5
MAX_CAMERAS = 64


class Models:
    """Atomic per-camera selection. Receiving a model never activates it."""

    def __init__(self, home):
        self.path = home and home / "bed-models.sqlite3"

    @contextmanager
    def db(self, create=False):
        if not self.path or (not create and not self.path.is_file()):
            yield None
            return
        if create:
            os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            if create:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS models (
                      camera TEXT NOT NULL, version TEXT PRIMARY KEY, created REAL NOT NULL,
                      payload BLOB NOT NULL);
                    CREATE TABLE IF NOT EXISTS selection (
                      camera TEXT PRIMARY KEY, active TEXT, previous TEXT);
                """)
            db.execute("BEGIN IMMEDIATE" if create else "BEGIN")
            yield db

    @staticmethod
    def decode(blob, camera, version):
        model.check(model.digest(blob) == version, "模型校验失败，请换用其他版本")
        return model.validate(blob, camera)

    @staticmethod
    def selected(db, camera):
        return db.execute("SELECT active,previous FROM selection WHERE camera=?", (camera,)).fetchone() or (
            None,
            None,
        )

    def put(self, raw, camera):
        model.validate(raw, camera)
        version = model.digest(raw)
        with self.db(True) as db:
            model.check(db is not None, "无法保存到本机")
            if (
                db.execute("SELECT count(DISTINCT camera) FROM models WHERE camera<>?", (camera,)).fetchone()[
                    0
                ]
                >= MAX_CAMERAS
            ):
                raise model.Invalid("模型库已达设备数量上限")
            db.execute(
                """INSERT INTO models VALUES(?,?,?,?) ON CONFLICT(version)
                       DO UPDATE SET payload=excluded.payload""",
                (camera, version, time.time(), raw),
            )
            protected = {version, *self.selected(db, camera)} - {None}
            rows = db.execute(
                "SELECT version FROM models WHERE camera=? ORDER BY created DESC, rowid DESC", (camera,)
            ).fetchall()
            other = [v for (v,) in rows if v not in protected]
            db.executemany(
                "DELETE FROM models WHERE version=?", [(v,) for v in other[KEEP - len(protected) :]]
            )
        return version

    def raw(self, camera, version):
        with self.db() as db:
            row = (
                None
                if db is None
                else db.execute(
                    "SELECT payload FROM models WHERE camera=? AND version=?", (camera, version)
                ).fetchone()
            )
            model.check(row, "找不到这个模型版本")
            self.decode(row[0], camera, version)
            return row[0]

    def load(self, camera, version=None):
        with self.db() as db:
            model.check(db is not None, "还没有启用模型")
            active, _ = self.selected(db, camera)
            model.check(active and (version is None or version == active), "本机未启用该版本")
            row = db.execute(
                "SELECT payload FROM models WHERE camera=? AND version=?", (camera, active)
            ).fetchone()
            model.check(row, "模型已丢失")
            return self.decode(row[0], camera, active)

    def select(self, camera, version, expected, rollback):
        with self.db(True) as db:
            active, previous = self.selected(db, camera)
            model.check(active == expected, "使用中的模型已更换，请刷新后核对")
            if rollback:
                model.check(previous and previous == version, "回滚目标已变更，请刷新后核对")
            if version is not None:
                row = db.execute(
                    "SELECT payload FROM models WHERE camera=? AND version=?", (camera, version)
                ).fetchone()
                model.check(row, "找不到这个模型版本")
                self.decode(row[0], camera, version)
            if version != active:
                db.execute("INSERT OR REPLACE INTO selection VALUES(?,?,?)", (camera, version, active))

    def catalog(self):
        result = {}
        with self.db() as db:
            if db is None:
                return result
            for camera, version, created, raw in db.execute(
                "SELECT * FROM models ORDER BY created DESC, rowid DESC"
            ):
                if camera not in result:
                    active, previous = self.selected(db, camera)
                    result[camera] = dict(active=active, previous=previous, versions=[])
                row = dict(version=version, created=created)
                try:
                    metrics = self.decode(raw, camera, version)["metrics"]
                    row.update(metrics=metrics, clearAllowed=model.clear_allowed(metrics))
                except (ValueError, TypeError, RecursionError):
                    row.update(damaged=True)
                result[camera]["versions"].append(row)
        return result


def control_busy(state, *, include_staged=True):
    jobs = state.reprints
    now = time.monotonic()
    return bool(jobs.busy or jobs.lock.locked() or state.bed_sampler.tasks
                or any(t.expires > now for t in jobs.tickets.values())
                or (include_staged and any(expires > now for _, expires in jobs.uploads.items.values()))
                or getattr(state, "compute_paused", lambda: False)()
                or (getattr(state, "replication", None) and state.replication.transferring)
                or any((task := getattr(getattr(p, "job", None), key, None)) and not task.done()
                       for p in jobs.printers for key in ("saving", "inflight")))


def measurement_block(state):
    from software_update import device_block

    if control_busy(state):
        return "正在传输、保存任务或等待开印确认"
    for printer in state.reprints.printers:
        row = printer.snapshot()
        # Only an explicit disconnected, inactive device can be ignored.
        if (row.get("online") is False and row.get("state") in
                (None, "UNKNOWN", "OFFLINE", "FINISH", "IDLE", "STOPPED", "CANCELLED", "FAILED")
                and not row.get("queue") and not row.get("photoJobs")):
            continue
        reason = device_block([row])
        if reason:
            return reason
    return ""


def analysis_blocked(state):
    from software_update import device_block

    if control_busy(state):
        return True
    inactive = ("UNKNOWN", "OFFLINE", "FINISH", "IDLE", "STOPPED", "CANCELLED", "FAILED")
    for printer in state.reprints.printers:
        row = printer.snapshot()
        # Only lightweight analysis may skip an explicitly disconnected 3D printer.
        if (row.get("kind") == "3d" and row.get("online") is False
                and row.get("connection", "offline") == "offline" and row.get("state") in inactive
                # A disconnected snapshot masks the last reported running/paused state.
                and getattr(printer, "data", {}).get("gcode_state", "UNKNOWN") in inactive
                and not any(row.get(k) for k in ("queue", "sending", "transferring"))):
            continue
        if device_block([row]):
            return True
    return False


def training_blocked(state):
    from software_update import device_block

    jobs = state.reprints
    return bool(
        jobs.busy
        or jobs.lock.locked()
        or state.bed_sampler.tasks
        or any(t.expires > time.monotonic() for t in jobs.tickets.values())
        or device_block([p.snapshot() for p in jobs.printers])
    )


def signature(rows):
    return sorted(
        (r["id"], r["revision"], r["sha256"], r["label"]) for r in rows if r["label"] in model.LABELS
    )


class Service:
    def __init__(self, plugins, photos, history):
        self.plugins = plugins
        self.scheduler = plugins.scheduler
        self.store = plugins.models
        self.photos = photos
        self.history = history

    def studio(self):
        c = getattr(self.photos.room, "center", None)
        if c and c.ready():
            return c

    def devices(self):
        rows = {
            shared_devices.fingerprint(d): d
            for d in configured(self.photos.config)
            if d.get("serial") and shared_devices.fingerprint(d)
        }

        if c := self.studio():
            for camera, p in c.devices.dynamic.items():
                if c.state.devices[camera]["kind"] == "3d":
                    rows.setdefault(camera, dict(id=p.info["id"], name=p.info["name"]))
        return rows

    async def import_version(self, camera, version):
        c = self.studio()
        if not c or not version:
            return
        entry = c.catalog.models().get(version)
        if not entry or entry["camera"] != camera:
            return
        try:
            await asyncio.to_thread(self.store.raw, camera, version)
            return
        except model.Invalid:
            pass
        try:
            from studio_plans import Conflict
            raw = await c.content.read(version)
        except Conflict:
            raise model.Invalid("模型版本尚未完整同步，请稍后再试") from None
        model.check(self.studio() is c and c.catalog.models().get(version) == entry)
        model.check(model.digest(raw) == version)
        await asyncio.to_thread(self.store.put, raw, camera)

    def rows(self, device):
        with self.photos.database() as db:
            return (
                bed_check.select_samples(db, device=device, shared=True, active=True)
                if db is not None
                else []
            )

    def packet(self, device, camera):
        with self.history.lock:
            runs = (
                self.history.connection()
                .execute(
                    "SELECT id,first,seen,ended FROM prints WHERE device=? AND format IS NULL", (device,)
                )
                .fetchall()
            )
        with self.photos.database() as db:
            model.check(db is not None, "还没有可用的标注")
            db.execute("BEGIN")
            rows = bed_check.select_samples(db, device=device, shared=True, active=True)

            def image(key):
                return db.execute("SELECT image FROM samples WHERE id=?", (key,)).fetchone()[0]

            data = model.features(rows, image, runs, camera)
            return data, signature(rows)

    def cameras(self, devices):
        models = self.store.catalog()
        rows = []
        for key in dict.fromkeys([*devices, *models]):
            d = devices.get(key)
            counts = {k: 0 for k in model.LABELS}
            if d:
                for r in self.rows(d["id"]):
                    if r["label"] in counts:
                        counts[r["label"]] += 1
            rows.append(
                dict(
                    camera=key,
                    device=d and d["id"],
                    name=d and d["name"],
                    **counts,
                    **models.get(key, dict(versions=[], active=None, previous=None)),
                )
            )
        return rows

    async def status(self):
        cameras = await asyncio.to_thread(self.cameras, self.devices())
        jobs, attempts = [], set()
        if c := self.studio():
            from studio_workloads import photos
            known = {item["camera"]: item for item in cameras}
            for key, profile in c.state.devices.items():
                if profile["kind"] != "3d":
                    continue
                samples = photos(c, key)
                item = known.get(key)
                if not item:
                    item = known[key] = dict(camera=key, name=profile["name"], device=None,
                                             versions=[], active=None, previous=None)
                    cameras.append(item)
                item.update(studio=True, **{label:sum(1 for s in samples if s["value"]["label"] == label)
                                             for label in model.LABELS})
            for uid, row in c.work.listing():
                if row["kind"] == "train":
                    jobs.append(dict(c.work.public(uid), camera=row["parameters"]["camera"], action="train"))
                    attempts.update(row.get("attempts", ()))
            for version, entry in c.catalog.models().items():
                key = entry["camera"]
                if key not in known:
                    known[key] = dict(camera=key, name=c.state.devices[key]["name"], device=None,
                                      versions=[], active=None, previous=None, clear=0, occupied=0)
                    cameras.append(known[key])
                versions = known[key]["versions"]
                if not any(v["version"] == version and not v.get("damaged") for v in versions):
                    versions[:] = [v for v in versions if v["version"] != version]
                    versions.append(dict(entry, studio=True))
                    versions.sort(key=lambda v: v["created"], reverse=True)
        self.scheduler.prune()
        return dict(
            cameras=cameras,
            enabled=model.Inspector.id in self.plugins.drivers,
            workers=[
                dict(
                    node=w["node"],
                    name=w["name"],
                    capability=w["capability"],
                    transport=w["transport"],
                    busy=compute.score(w) is None,
                )
                for w in self.plugins.choices(all_capabilities=True)
                if w["capability"] in ("bed-train", "bed-infer") and compute.public(w.get("compute"))
            ],
            jobs=[
                dict(
                    id=t.id,
                    camera=t.options["camera"],
                    phase=t.phase,
                    worker=t.worker,
                    attempts=t.attempts,
                    progress=t.progress,
                    message=t.message, reasons=t.reasons, waiting=int(t.age()),
                    action="train" if t.options["provider"] == model.Trainer.id else "distribute",
                )
                for t in self.scheduler.tasks.values()
                if "camera" in t.options and t.id not in attempts
            ] + jobs,
        )

    async def assist(self, device, raw):
        # Always on this host, with this camera's selected version. No network,
        # no labeling side effects and no cached frame when the camera fails.
        driver = self.plugins.drivers.get(model.Inspector.id)
        if not driver or not raw:
            return None
        try:
            camera = next((k for k, d in self.devices().items() if d["id"] == device), None)
            if camera is None:
                return None

            def predict():
                doc = self.store.load(camera)
                return dict(**model.infer(doc, raw), version=model.digest(model.encode(doc)))

            async with asyncio.timeout(1):
                prediction = await asyncio.to_thread(predict)
            if driver is self.plugins.drivers.get(model.Inspector.id):
                return prediction
        except Exception:
            # Broken or unselected models must not block the human review.
            return None

    async def train(self, ident, camera, device, target):
        options = dict(provider=model.Trainer.id, camera=camera)
        if self.plugins.preparing:
            raise HTTPException(409, "正在读取标注照片")
        self.plugins.preparing = True
        try:
            raw, expected = await asyncio.to_thread(self.packet, device, camera)
            if not expected:
                raise model.Invalid("还没有标注为空板或有物品的共享照片")
            if not await self.unchanged(camera, device, expected):
                raise model.Invalid("标注或设备已变更，请重试")

            async def receive(t):
                if not await self.unchanged(camera, device, expected):
                    raise compute.Failed("训练期间标注或设备已变更，请重新训练")
                try:
                    await asyncio.to_thread(model.verify_result, raw, t.data, camera)
                    await asyncio.to_thread(self.store.put, t.data, camera)
                except (ValueError, KeyError, TypeError, RecursionError):
                    raise compute.Failed("返回的模型或分组验证数据与本机不符") from None

            return self.scheduler.launch(
                ident,
                options,
                raw,
                target=target,
                consume=receive,
                validate_input=lambda: self.unchanged(camera, device, expected),
            )
        finally:
            self.plugins.preparing = False

    async def unchanged(self, camera, device, expected):
        return (
            self.devices().get(camera, {}).get("id") == device
            and signature(await asyncio.to_thread(self.rows, device)) == expected
        )

    async def distribute(self, ident, camera, version, target):
        if not target or target == self.plugins.room.identity["nodeId"]:
            raise model.Invalid("请选择其他已启用辅助判断的主机")
        opts = dict(provider=model.Inspector.id, camera=camera, version=version, operation="install")
        raw = await asyncio.to_thread(self.store.raw, camera, version)

        async def receipt(t):
            if t.data != model.encode({"installed": version}):
                raise compute.Failed("未收到对应版本的保存回执")

        return self.scheduler.launch(ident, opts, raw, target=target, consume=receipt)

    async def change(self, data):
        args = {
            "train": {"id", "target"},
            "queue-train": {"id", "target"},
            "distribute": {"id", "target", "version"},
            "activate": {"version", "expected"},
            "rollback": {"version", "expected"},
            "predict": {"photo"},
            "cancel": {"id"},
        }
        action = data.get("action")
        if (
            not isinstance(action, str)
            or action not in args
            or set(data) != {"action", "camera"} | args[action]
        ):
            raise HTTPException(400, "未知的模型操作")
        for k in set(data) - {"action"}:
            if data[k] is None and (k in ("target", "expected") or k == "version" and action == "activate"):
                continue
            pattern = compute.ID if k in ("photo", "id", "target") else model.DIGEST
            if not isinstance(data[k], str) or not pattern.fullmatch(data[k]):
                raise HTTPException(400, "请重新选择设备或版本")
        camera = data["camera"]
        d = self.devices().get(camera)
        c = self.studio()
        shared = bool(c and camera in c.state.devices and c.state.devices[camera]["kind"] == "3d")
        if not d and (action == "predict" or action in ("train", "queue-train") and not shared):
            raise HTTPException(404, "请在采集照片的主机上操作")
        if action == "predict":
            raw = await asyncio.to_thread(
                self.photos.raw, data["photo"], device=d["id"], shared=True, active=True
            )
            return {"prediction": await self.assist(d["id"], raw)}
        if action in ("train", "queue-train"):
            if action == "train" and not self.scheduler.candidates({"provider": model.Trainer.id}, data["target"]):
                raise HTTPException(409, "请先启用清床模型训练，或选择排队等待")
            if shared:
                from studio_plans import Conflict
                from studio_workloads import training
                if self.plugins.preparing:
                    raise HTTPException(409, "正在读取标注照片")
                self.plugins.preparing = True
                try:
                    raw, samples = await training(c, camera)
                    options = dict(provider=model.Trainer.id, camera=camera)
                    result = await c.work.create(data["id"], options, raw, samples=samples,
                        name=c.state.devices[camera]["name"] + " 清床模型", target=data["target"])
                    return {"id": result["id"]}
                except Conflict as exc:
                    raise HTTPException(409, str(exc)) from None
                finally:
                    self.plugins.preparing = False
            task = await self.train(data["id"], camera, d["id"], data["target"])
            return {"id": task.id}
        if action == "distribute":
            await self.import_version(camera, data["version"])
            task = await self.distribute(data["id"], camera, data["version"], data["target"])
            return {"id": task.id}
        if action == "cancel":
            if c and (job := c.work.get(data["id"])):
                if (job["kind"] != "train" or job["parameters"]["camera"] != camera
                        or job["status"] not in ("waiting", "running")):
                    raise HTTPException(409, "计算任务已变更")
                await c.submit("compute", dict(action="cancel", id=data["id"], previous=job["attempt"]))
                return {"ok": True}
            task = self.scheduler.lookup(data["id"])
            if task.options.get("camera") != camera or task.expires is not None:
                raise HTTPException(409, "计算任务已变更")
            self.scheduler.cancel(task)
        else:
            if model.Inspector.id not in self.plugins.drivers and data["version"]:
                raise model.Invalid("请先在本机启用清床辅助判断插件")
            await self.import_version(camera, data["version"])
            await asyncio.to_thread(
                self.store.select, camera, data["version"], data["expected"], action == "rollback"
            )
        return {"ok": True}

    def install(self, admin):
        import mesh

        @admin.get(API)
        async def status():
            try:
                return await self.status()
            except (sqlite3.Error, OSError, ValueError):
                raise HTTPException(503, "无法读取本机模型或数据集") from None

        @admin.post(API)
        async def edit(req: Request):
            if mesh.TUNNEL in req.scope:
                raise HTTPException(403)
            try:
                return await self.change(await mesh.settings_body(req, limit=1024))
            except model.Invalid as exc:
                raise HTTPException(409, str(exc)) from None
            except (sqlite3.Error, OSError, ValueError, RecursionError):
                raise HTTPException(503, "无法读取样本或保存模型，请检查本机存储") from None
