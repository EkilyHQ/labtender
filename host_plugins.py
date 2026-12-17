"""Operator-enabled providers shipped with the host, never executable code from peers."""

import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlencode
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import Response

import bambu_slicer as bambu
import jobs
import bed_ai
import bed_model
import compute
import new_jobs
import reprint
from slice_info import read_slices

# Register reviewed adapters here. Only capability-specific, versioned operations
# below are callable from another machine. Installation state is always local.
PROVIDERS = {d.id: d for d in (bambu.BambuStudio, bed_model.Trainer, bed_model.Inspector)}
PREFIX = "/manage/slicing/jobs"
JOB = re.compile(PREFIX + r"/([0-9a-f]{32})")
DOWNLOAD = re.compile(JOB.pattern + r"/download")
PREVIEW = re.compile(JOB.pattern + r"/preview(?:/paths)?")
CANCEL = re.compile(JOB.pattern + r"/cancel")
TTL = 600
TIME_LIMIT = 600
CAPACITY = 2


def permitted(method, path):
    return (
        method == "GET"
        and (JOB.fullmatch(path) or DOWNLOAD.fullmatch(path) or PREVIEW.fullmatch(path))
        or method == "POST"
        and (JOB.fullmatch(path) or CANCEL.fullmatch(path))
    )


def public_capabilities(value):
    """Project only supported fields, never file names, paths or command lines."""
    if not isinstance(value, list):
        return []
    result = []
    seen = set()
    for item in value[:16]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        provider = PROVIDERS.get(item["id"])
        if (
            not provider
            or provider.id in seen
            or item.get("capability") != provider.capability
            or not isinstance(item.get("presets"), list)
        ):
            continue
        presets = []
        for row in item["presets"][:128]:
            if (
                isinstance(row, dict)
                and isinstance(row.get("model"), str)
                and bambu.MODEL.fullmatch(row["model"])
                and row.get("diameter") in bambu.DIAMETERS
                and isinstance(row.get("quality"), str)
                and row["quality"].isprintable()
                and len(row["quality"]) <= 64
            ):
                presets.append({k: row[k] for k in ("model", "diameter", "quality")})
        if presets or provider.capability != "slice":
            seen.add(provider.id)
            result.append(
                dict(
                    id=provider.id,
                    name=provider.name,
                    capability=provider.capability,
                    compute=compute.public(item.get("compute")),
                    reslice=item.get("reslice") is True,
                    busy=item.get("busy") is True,
                    presets=presets,
                )
            )
    return result


def options_for(req, *, compute=False):
    values = dict(req.query_params)
    adapter = PROVIDERS.get(values.get("provider"))
    if adapter and adapter.capability != "slice":
        if compute and len(req.query_params.multi_items()) == len(values):
            try:
                return adapter.validate(values)
            except (ValueError, TypeError):
                raise HTTPException(400, "不支持的计算参数") from None
        raise HTTPException(400, "不支持的计算参数")
    keys = {"provider", "format", "model", "plate"}
    if values.get("format") == "stl":
        keys |= {"diameter", "color", "bed"}
        if (
            values.get("diameter") not in bambu.DIAMETERS
            or values.get("bed") not in bambu.BEDS
            or values.get("plate") != "1"
            or not re.fullmatch("[0-9A-F]{6}", values.get("color", ""))
        ):
            raise HTTPException(400, "请选择有效的喷嘴、打印板和颜色")
    elif values.get("format") == "mesh":
        keys |= {"diameter", "bed", "material"}
        if (values.get("diameter") not in bambu.DIAMETERS
                or values.get("bed") not in bambu.BEDS
                or values.get("material") not in ("source", "basic")):
            raise HTTPException(400, "请核对目标喷嘴、打印板和耗材选择")
    elif values.get("format") != "3mf":
        raise HTTPException(400, "仅支持 3MF 工程或 STL 模型")
    if (
        set(values) != keys
        or len(req.query_params.multi_items()) != len(keys)
        or not bambu.MODEL.fullmatch(values["model"])
        or values["provider"] not in PROVIDERS
        or not re.fullmatch("[1-9][0-9]{0,3}", values["plate"])
    ):
        raise HTTPException(400, "切片选项无效")
    return values


def environment(directory):
    # Do not forward service secrets, proxy credentials or a user's slicer profile.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "LANG",
            "LC_ALL",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "XAUTHORITY",
            "LD_LIBRARY_PATH",
            "XDG_RUNTIME_DIR",
        }
    }
    for name in (
        "HOME",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "TMPDIR",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
    ):
        env[name] = str(directory)
    return env


async def run_cli(argv, folder, item):
    process = subprocess.Popen(
        argv,
        cwd=folder,
        env=environment(folder),
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        async with asyncio.timeout(TIME_LIMIT):
            while process.poll() is None:
                if item.cancelled:
                    return
                await asyncio.sleep(0.2)
        if process.returncode:
            raise bambu.Invalid("Bambu Studio 切片失败，请检查模型、盘号和官方预设。")
    finally:
        if process.poll() is None:
            process.kill()
            await asyncio.to_thread(process.wait, timeout=5)


@dataclass
class Job:
    id: str
    owner: tuple
    digest: str
    options: dict
    phase: str = "checking"
    message: str = ""
    cancelled: bool = False
    data: bytes | None = None
    result: dict | None = None
    task: asyncio.Task | None = None
    expires: float | None = None
    scheduled: bool = False
    retryable: bool = False
    progress: int = 5

    def public(self):
        return dict(
            id=self.id, phase=self.phase, message=self.message, result=self.result,
            inputSha256=self.digest, retryable=self.retryable, progress=self.progress
        )


class Plugins:
    def __init__(self, home, room, persist, *, demo=False):
        self.path = home / "plugins.json" if home and not demo else None
        self.room, self.persist = room, persist
        self.preview_slot = asyncio.Semaphore(1)
        self.scheduler = compute.Scheduler(self)
        self.models = bed_ai.Models(home if self.path else None)
        self.training_blocked = lambda: False
        self.preparing = False
        self.preferences = {}
        self.degraded = False
        self.drivers = {}
        self.items = {}
        self.uploading = False
        self.changing = False
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_bytes())
                if not isinstance(data, dict) or any(type(v) is not bool for v in data.values()):
                    raise ValueError
                self.preferences = data
            except (OSError, ValueError, RecursionError):
                self.degraded = True
        for key in self.preferences.keys() & PROVIDERS.keys():
            if self.preferences[key]:
                self.drivers[key] = self.driver(key)

    def driver(self, key):
        provider = PROVIDERS[key]
        return provider(self.models) if provider is bed_model.Inspector else provider()

    def blocked(self, capability):
        return capability == "bed-train" and self.training_blocked()

    @property
    def busy(self):
        return self.changing or self.uploading or any(job.expires is None for job in self.items.values())

    @property
    def pending(self):
        return self.busy or self.preparing or self.scheduler.pending or any(j.phase == "ready" and not j.cancelled for j in self.items.values())

    def catalog(self):
        return [
            dict(
                id=k,
                name=v.name,
                version=v.version,
                capability=v.capability,
                installed=k in self.preferences,
                enabled=self.preferences.get(k, False),
                available=bool(k in self.drivers and (v.capability != "slice" or self.drivers[k].presets)),
                busy=self.busy,
                error=self.degraded,
            )
            for k, v in PROVIDERS.items()
        ]

    def capabilities(self):
        stats = compute.resources() if self.drivers else None
        return [
            dict(id=k, name=d.name, capability=d.capability, presets=getattr(d, "presets", []), busy=self.busy or self.blocked(d.capability), compute=stats,
                 reslice=getattr(d, "reslice", False))
            for k, d in self.drivers.items()
            if self.preferences.get(k) and (d.capability != "slice" or d.presets)
        ]

    def choices(self, *, all_capabilities=False):
        local = self.room.identity
        rows = [
            dict(
                node=local["nodeId"],
                name=local.get("name", "本机"),
                transport="local",
                provider=d["id"],
                engine=d["name"],
                capability=d["capability"], compute=d.get("compute"),
                reslice=d.get("reslice", False),
                presets=d["presets"],
                busy=d["busy"],
            )
            for d in self.capabilities() if all_capabilities or d["capability"] == "slice"
        ]
        for pk, link in self.room.links.items():
            if not self.room.connected(pk):
                continue
            for d in self.room.capabilities.get(pk, []):
                if not all_capabilities and d["capability"] != "slice":
                    continue
                rows.append(
                    dict(
                        node=link["node"],
                        name=link["name"],
                        provider=d["id"],
                        engine=d["name"],
                        capability=d["capability"], compute=d.get("compute"),
                        reslice=d.get("reslice", False),
                        presets=d["presets"],
                        busy=d["busy"],
                        transport="lan" if self.room.visible[pk].direct else "tailscale",
                    )
                )
        return rows

    async def change(self, data):
        if not self.path or self.degraded:
            raise HTTPException(403, "当前主机无法修改插件设置")
        if (
            set(data) != {"id", "action"}
            or not isinstance(data["id"], str)
            or data["id"] not in PROVIDERS
            or data["action"] not in ("enable", "disable", "remove", "refresh")
        ):
            raise HTTPException(400, "未知插件或操作")
        if self.busy:
            raise HTTPException(409, "计算任务尚未结束")
        k, action = data["id"], data["action"]
        preferences = self.preferences.copy()
        if action == "remove":
            preferences.pop(k, None)
        elif action == "refresh":
            if not preferences.get(k):
                raise HTTPException(409, "请先启用插件")
        else:
            preferences[k] = action == "enable"
        self.changing = True
        try:
            # Loading all stock presets can touch hundreds of JSON files.
            # Keep MQTT collection and peer heartbeats responsive.
            driver = await asyncio.to_thread(self.driver, k) if preferences.get(k) else None
            self.persist(self.path, preferences)
        except OSError:
            raise HTTPException(503, "无法保存插件设置") from None
        finally:
            self.changing = False
        self.preferences = preferences
        if driver:
            self.drivers[k] = driver
        else:
            self.drivers.pop(k, None)
            # Already completed, origin-scoped downloads expire normally.
            # Disabling the provider prevents any new work immediately.
        return self.catalog()

    def owner(self, req):
        import mesh

        if req is None or mesh.TUNNEL not in req.scope:
            return ("local",)
        caller = req.scope.get(mesh.CALLER)
        if not req.scope[mesh.TUNNEL]() or caller not in self.room.links:
            raise HTTPException(403)
        link = self.room.links[caller]
        return caller, link["node"], link["key"]

    def authorized(self, job):
        if job.owner == ("local",):
            return True
        caller, node, key = job.owner
        ref = self.room.links.get(caller)
        return bool(ref and ref["node"] == node and ref["key"] == key)

    def prune(self):
        now = time.monotonic()
        for key, job in list(self.items.items()):
            if not self.authorized(job):
                job.cancelled = True
            if job.expires is not None and (job.expires <= now or job.cancelled):
                del self.items[key]

    def lookup(self, req, ident, *, scheduled=False):
        self.prune()
        job = self.items.get(ident)
        if not job or job.scheduled != scheduled or job.owner != self.owner(req):
            raise HTTPException(404, "任务不存在或已过期")
        return job

    async def execute(self, item, raw, driver):
        try:
            if driver.capability != "slice":
                loop = asyncio.get_running_loop()

                def update(phase, progress):
                    if item.expires is None:
                        item.phase, item.progress = phase, progress

                def report(phase, progress):
                    if item.cancelled or not self.authorized(item):
                        raise bed_model.Invalid("计算任务已取消")
                    loop.call_soon_threadsafe(update, phase, progress)

                content = await asyncio.to_thread(driver.run, raw, item.options, report)
                item.result = dict(size=len(content), sha256=hashlib.sha256(content).hexdigest())
                item.data, item.phase, item.progress = content, "ready", 100
                return
            with tempfile.TemporaryDirectory(prefix="labtender-slice-") as directory:
                folder = Path(directory)
                if shutil.disk_usage(folder).free < 768 * 1024**2:
                    raise bambu.Invalid("切片主机临时空间不足，请至少留出 768 MiB。")
                argv, expected = await asyncio.to_thread(driver.prepare, folder, raw, item.options)
                del raw
                if item.cancelled or not self.authorized(item):
                    return
                item.phase, item.progress = "slicing", 30
                await run_cli(argv, folder, item)
                if item.cancelled or not self.authorized(item):
                    return
                item.phase, item.progress = "verifying", 85
                result = await asyncio.to_thread(driver.verify, folder, item.options, expected)
                content = await asyncio.to_thread((folder / bambu.OUTPUT).read_bytes)
                if (
                    len(content) > jobs.LIMIT
                    or len(content) != result["size"]
                    or hashlib.sha256(content).hexdigest() != result["sha256"]
                ):
                    raise ValueError
            item.data, item.result, item.phase, item.progress = content, result, "ready", 100
        except (bambu.Invalid, bed_model.Invalid) as exc:
            item.phase, item.message = "failed", str(exc)
        except TimeoutError:
            item.retryable = True
            item.phase, item.message = "failed", "切片超时，请简化模型后重试。"
        except Exception:
            item.retryable = True
            if driver.capability == "slice":
                item.phase, item.message = "failed", "无法切片，请检查工程完整性、机型和主机上的 Bambu Studio。"
            else:
                item.phase, item.message = "failed", "无法处理样本或模型，请核对数据和存储空间"
        finally:
            if item.cancelled or not self.authorized(item):
                item.data, item.result, item.phase = None, None, "cancelled"
            item.expires = time.monotonic() + TTL
            if item.cancelled:
                self.prune()
            else:
                asyncio.get_running_loop().call_later(TTL, self.prune)

    async def close(self):
        await self.scheduler.close()
        for item in self.items.values():
            item.cancelled = True
        await asyncio.gather(*(j.task for j in list(self.items.values()) if j.task), return_exceptions=True)
        self.items.clear()

    async def submit(self, ident, req, options, raw=None, *, scheduled=False):
        driver = self.drivers.get(options["provider"])
        if not driver or (driver.capability == "slice" and not any(
                p["model"] == options["model"] and ("diameter" not in options
                or p["diameter"] == options["diameter"]) for p in driver.presets)):
            raise HTTPException(409, "请先在计算主机启用插件并确认配置")
        self.prune()
        if self.uploading or self.changing:
            raise HTTPException(409, "主机正接收模型或更新插件，请稍后再试")
        self.uploading = True
        try:
            if driver.capability != "slice" and not scheduled:
                raise HTTPException(400, "请通过计算调度提交")
            if raw is None:
                raw = await new_jobs.read_upload(req, jobs.LIMIT if driver.capability == "slice" else 1024**2)
            owner = self.owner(req)
            digest = hashlib.sha256(raw).hexdigest()
            if ident in self.items:
                prior = self.lookup(req, ident, scheduled=scheduled)
                if prior.options != options or prior.digest != digest:
                    raise HTTPException(409, "任务编号已用于不同的模型或选项")
                return prior.public()
            if any(j.expires is None for j in self.items.values()):
                raise HTTPException(409, "该主机正在计算，请稍后再试")
            if len(self.items) >= CAPACITY:
                # Failed/cancelled jobs carry no downloadable result.
                for old in list(self.items.values()):
                    if old.expires is not None and old.data is None:
                        self.items.pop(old.id)
                        break
            if len(self.items) >= CAPACITY:
                raise HTTPException(409, "暂存空间已满，请先取回已有切片，或等待十分钟")
            if scheduled:
                stats = compute.resources()
                if self.blocked(driver.capability) or not stats or compute.score(dict(capability=driver.capability, compute=stats,
                                                   busy=False, transport="local")) is None:
                    raise HTTPException(409, "计算资源暂时不足")
                self.scheduler.receipts.reserve("worker", ident)
            job = self.items[ident] = Job(ident, owner, digest, options, scheduled=scheduled)
            job.task = asyncio.create_task(self.execute(job, raw, driver))
            return job.public()
        finally:
            self.uploading = False

    def install(self, admin):
        import mesh

        self.scheduler.install(admin)

        @admin.get("/manage/plugins")
        async def catalog():
            return self.catalog()

        @admin.post("/manage/plugins")
        async def change(req: Request):
            return await self.change(await mesh.settings_body(req))

        @admin.get("/manage/slicing")
        async def workers():
            return self.choices()

        @admin.post(PREFIX + "/{ident}")
        async def submit(ident: str, req: Request):
            if not JOB.fullmatch(req.url.path):
                raise HTTPException(404)
            options = options_for(req)
            return await self.submit(ident, req, options)

        @admin.post("/manage/files/reslice/{ident}")
        async def reslice(ident: str, req: Request):
            # Do not expose the local library lookup to tunnels. Only the regular
            # scoped binary job endpoint can be reached from a paired worker.
            data = await mesh.settings_body(req, limit=512)
            opts = options_for(req)
            sha, node = data.get("sha256"), data.get("node")
            if (mesh.TUNNEL in req.scope or not self.room.files or opts["format"] != "mesh"
                    or not mesh.NODE.fullmatch(ident) or set(data) != {"sha256", "node"}
                    or not isinstance(sha, str) or not mesh.KEY.fullmatch(sha)
                    or not isinstance(node, str) or not mesh.NODE.fullmatch(node)):
                raise HTTPException(400, "请选择文件、打印盘和切片主机")
            worker = next((w for w in self.choices() if w["node"] == node and w["reslice"]
                           and w["provider"] == opts["provider"] and any(
                               p["model"] == opts["model"] and p["diameter"] == opts["diameter"]
                               for p in w["presets"])), None)
            if not worker:
                raise HTTPException(409, "切片主机离线、版本过旧或缺少目标预设，请重新选择")
            peer = next((k for k, v in self.room.links.items() if v["node"] == node), None)
            link = self.room.links.get(peer)
            doc = await self.room.files.asset(sha, int(opts["plate"]), "download")
            raw = doc.body
            if not 0 < len(raw) <= jobs.LIMIT or hashlib.sha256(raw).hexdigest() != sha:
                raise HTTPException(409, "原件校验失败，请刷新文件库")
            if node == self.room.identity["nodeId"]:
                return await self.submit(ident, req, opts, raw)
            if not link or self.room.links.get(peer) is not link:
                raise HTTPException(409, "配对已变化，请重新选择切片主机")
            payload = await self.room.file_request(peer, PREFIX + "/" + ident, 4096,
                                                   body=raw, query=urlencode(opts))
            try:
                reply = json.loads(payload)
                if (reply["id"] != ident or reply["inputSha256"] != sha):
                    raise ValueError
                return reply
            except (KeyError, TypeError, ValueError, RecursionError):
                raise HTTPException(502, "无法确认切片任务，请重新查询") from None

        @admin.get(PREFIX + "/{ident}")
        async def status(ident: str, req: Request):
            return self.lookup(req, ident).public()

        @admin.get(PREFIX + "/{ident}/download")
        async def result(ident: str, req: Request):
            item = self.lookup(req, ident)
            if item.phase != "ready" or not item.data:
                raise HTTPException(409, "切片尚未就绪")
            return reprint.download(item.data, "slice-" + item.result["sha256"][:8] + ".gcode.3mf")

        @admin.get(compute.PREFIX + "/{ident}/preview")
        @admin.get(compute.PREFIX + "/{ident}/preview/paths")
        @admin.get(PREFIX + "/{ident}/preview")
        @admin.get(PREFIX + "/{ident}/preview/paths")
        async def preview(ident: str, req: Request):
            # The worker already owns the verified bytes. Reuse these under
            # the same authorization and TTL, without staging a print job or
            # storing a second copy on the origin host.
            automatic = req.url.path.startswith(compute.PREFIX + "/")
            lookup = self.scheduler.lookup if automatic else lambda key: self.lookup(req, key)
            if not automatic and not PREVIEW.fullmatch(req.url.path):
                raise HTTPException(404)
            paths = req.url.path.endswith("/paths")
            headers = {"Cache-Control": "no-store"}

            def render(item):
                plate = item.result["plate"]
                obj = jobs.Archive(io.BytesIO(item.data), "resliced.gcode.3mf", plate)
                if obj.info["sha256"] != item.result["sha256"]:
                    raise ValueError
                if paths:
                    return Response(obj.paths(), media_type="text/plain",
                                    headers={**headers, "Content-Encoding": "gzip"})
                info = obj.info | {"cover": False, "top": False,
                                   "slice": read_slices(item.data, [plate]).get(plate, {})}
                return Response(json.dumps(info, allow_nan=False), media_type="application/json", headers=headers)

            async with self.preview_slot:
                item = lookup(ident)
                if (item.phase != "ready" or not item.data or not item.result.get("preview")
                        or item.options.get("format") != "mesh"):
                    raise HTTPException(409, "重切预览不可用")
                try:
                    reply = await asyncio.to_thread(render, item)
                except (ValueError, KeyError, RuntimeError, OSError, OverflowError):
                    raise HTTPException(409, "无法生成重切预览") from None
                if lookup(ident) is not item:
                    raise HTTPException(404)
                return reply

        @admin.post(PREFIX + "/{ident}/cancel")
        async def cancel(ident: str, req: Request):
            await mesh.settings_body(req, limit=64)
            item = self.lookup(req, ident)
            item.cancelled = True
            self.prune()
            return {"ok": True}
