"""Origin-owned scheduling for installed, explicitly enabled, one-hop providers.

Workers never delegate. The origin retains the only copy of the input needed for
retries. A missing acknowledgement is not evidence that a worker stopped.
"""

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from urllib.parse import urlencode

import psutil
from fastapi import HTTPException, Request
from fastapi.responses import Response

import jobs
import new_jobs

PREFIX = "/manage/compute/jobs"
WORK = "/manage/compute/work"
WORK_ID = re.compile(WORK + r"/[a-f0-9]{32}")
ID = re.compile(r"[a-f0-9]{32}")
CANCEL = re.compile(WORK_ID.pattern + "/cancel")
FETCH = re.compile(WORK_ID.pattern + "(?:/download)?")
TTL = 600
DEADLINE = 1200
POLL = 0.7
MAX_ATTEMPTS = 3
MAX_WAIT = 90


def permitted(method, path):
    return bool(
        (method == "POST" and (WORK_ID.fullmatch(path) or CANCEL.fullmatch(path)))
        or (method == "GET" and FETCH.fullmatch(path))
    )


@lru_cache(maxsize=1)
def _sample_cpu(second):
    # Multiple dispatches in one tick must not reset one another’s sample interval.
    return int(psutil.cpu_percent())


def resources():
    try:
        return dict(
            version=1,
            cores=min(os.cpu_count() or 1, 1024),
            cpu=_sample_cpu(int(time.monotonic())),
            memory=min(psutil.virtual_memory().available >> 20, 2**24),
            free=min(shutil.disk_usage(tempfile.gettempdir()).free >> 20, 2**30),
        )
    except (psutil.Error, OSError, ValueError):
        return None


def public(info):
    limits = {"version": 1, "cores": 1024, "cpu": 100, "memory": 2**24, "free": 2**30}
    if (
        not isinstance(info, dict)
        or any(type(info.get(k)) is not int or not 0 <= info[k] <= m for k, m in limits.items())
        or info["version"] != 1
        or not info["cores"]
    ):
        return None
    return {k: info[k] for k in limits}


def compatible(row, options):
    if row["provider"] != options["provider"] or not public(row.get("compute")):
        return False
    if row["capability"] != "slice":
        return True
    return (options.get("format") != "mesh" or row["reslice"]) and any(
        p["model"] == options["model"] and ("diameter" not in options or p["diameter"] == options["diameter"])
        for p in row["presets"]
    )


def score(row):
    m = row["compute"]
    heavy = row["capability"] in ("slice", "bed-train")
    if (
        row["busy"]
        or m["cpu"] >= (65 if row["capability"] == "bed-train" else 95)
        or m["memory"] < (512 if heavy else 64)
        or m["free"] < (768 if heavy else 8)
    ):
        return None
    # Cap machine size so a saturated workstation can lose to an idle laptop.
    return (min(m["cores"], 24) * 4 + min(m["memory"] / 512, 24)) * (100 - m["cpu"]) / 100 + {
        "local": 6,
        "lan": 3,
        "tailscale": 0,
    }[row["transport"]]


class Receipts:
    """Keep bounded tombstones, never camera data or task options, across restarts."""

    def __init__(self, path, persist):
        self.path, self.persist = path, persist
        self.rows = {}
        if path and path.exists():
            try:
                data = json.loads(path.read_bytes())
                if not isinstance(data, dict) or any(
                    not re.fullmatch("[a-f0-9]{64}", k) or type(t) is not int for k, t in data.items()
                ):
                    raise ValueError
                self.rows = data
            except (ValueError, RecursionError, OSError):
                self.rows = None

    def reserve(self, prefix, ident):
        if self.rows is None:
            raise HTTPException(503, "计算任务记录不可用")
        key = sha256((prefix + ident).encode()).hexdigest()
        now = int(time.time())
        rows = {k: t for k, t in self.rows.items() if t > now}
        if key in rows:
            raise HTTPException(409, "该任务已处理或中断，无法重复执行")
        if len(rows) >= 4096:
            raise HTTPException(409, "计算任务记录已满，请稍后再试")
        rows[key] = now + 86400
        if self.path:
            try:
                self.persist(self.path, rows)
            except OSError:
                raise HTTPException(503, "无法写入计算任务记录") from None
        self.rows = rows


@dataclass
class Task:
    id: str
    options: dict
    digest: str
    target: str | None
    phase: str = "waiting"
    message: str = ""
    worker: str = ""
    node: str = ""
    attempts: int = 0
    progress: int = 0
    result: dict | None = None
    data: bytes | None = None
    runner: asyncio.Task | None = None
    expires: float | None = None
    cancelled: bool = False

    def public(self):
        return dict(
            id=self.id,
            phase=self.phase,
            message=self.message,
            worker=self.worker,
            node=self.node,
            attempts=self.attempts,
            progress=self.progress,
            result=self.result,
            inputSha256=self.digest,
        )


class Aborted(Exception):
    pass


class Failed(Exception):
    pass


class Scheduler:
    def __init__(self, plugins):
        self.plugins, self.room = plugins, plugins.room
        self.tasks = {}
        self.receipts = Receipts(
            plugins.path and plugins.path.with_name("compute-receipts.json"), plugins.persist
        )
        self.closing = False

    @property
    def pending(self):
        return any(t.expires is None or t.data is not None for t in self.tasks.values())

    def prune(self):
        for ident, t in list(self.tasks.items()):
            if t.expires is not None and (t.cancelled or t.expires <= time.monotonic()):
                del self.tasks[ident]

    def lookup(self, ident):
        self.prune()
        item = self.tasks.get(ident)
        if not item or item.cancelled:
            raise HTTPException(404, "计算任务已结束或不存在")
        return item

    def candidates(self, options, target):
        return [
            r
            for r in self.plugins.choices(all_capabilities=True)
            if (not target or r["node"] == target) and compatible(r, options)
        ]

    def launch(self, ident, options, raw, *, target=None, consume=None, validate_input=None):
        if not isinstance(ident, str) or not ID.fullmatch(ident) or not 0 < len(raw) <= jobs.LIMIT:
            raise HTTPException(400, "任务编号或计算输入无效")
        self.prune()
        digest = sha256(raw).hexdigest()
        if ident in self.tasks:
            item = self.lookup(ident)
            if (item.options, item.digest, item.target) != (options, digest, target):
                raise HTTPException(409, "同一编号的计算输入或选项已变更")
            return item
        if len(self.tasks) >= 4:
            for old in list(self.tasks.values()):
                if old.expires is not None and old.data is None:
                    del self.tasks[old.id]
                    break
        if self.closing or len(self.tasks) >= 4 or sum(t.expires is None for t in self.tasks.values()) >= 2:
            raise HTTPException(409, "正在处理其他计算任务，请稍后重试")
        if not self.candidates(options, target):
            raise HTTPException(409, "没有启用对应插件且兼容的在线主机")
        self.receipts.reserve("origin", ident)
        task = self.tasks[ident] = Task(ident, options, digest, target)
        task.runner = asyncio.create_task(self.run(task, raw, consume, validate_input))
        task.runner.add_done_callback(
            lambda _: (
                self.tasks.pop(ident, None) if task.cancelled and self.tasks.get(ident) is task else None
            )
        )
        return task

    def check(self, t):
        if t.cancelled or self.closing:
            raise Aborted

    def peer(self, node):
        if node == self.room.identity["nodeId"]:
            return None, None
        for pk, link in self.room.links.items():
            if link["node"] == node:
                return pk, link
        raise Failed("配对已解除，计算任务已终止")

    async def request(self, pk, link, ident, action, options=None, raw=None):
        if pk is None:
            if action == "post":
                return await self.plugins.submit(ident, None, options, raw, scheduled=True)
            job = self.plugins.lookup(None, ident, scheduled=True)
            if action == "cancel":
                job.cancelled = True
                self.plugins.prune()
                return
            if action == "download":
                return job.data
            return job.public()
        if self.room.links.get(pk) is not link:
            raise Failed("配对已变化，计算任务已终止")
        url = WORK + "/" + ident
        if action == "download":
            return await self.room.file_request(pk, url + "/download", jobs.LIMIT)
        if action == "cancel":
            return await self.room.file_request(pk, url + "/cancel", 128, body=b"{}")
        response = await self.room.file_request(
            pk, url, 8192, body=raw, query=urlencode(options) if options else ""
        )
        return json.loads(response)

    async def attempt(self, t, raw, validate_input):
        pk, link = self.peer(t.node)
        ident = sha256(f"{self.room.identity['nodeId']}:{t.id}:{t.attempts}".encode()).hexdigest()[:32]
        ack = uncertain = False
        delay = POLL
        action = "post"
        result = None
        t.progress = 3
        try:
            while True:
                self.check(t)
                try:
                    if action == "download":
                        data = await self.request(pk, link, ident, "download")
                        self.check(t)
                        if (
                            result is None
                            or not data
                            or len(data) != result["size"]
                            or sha256(data).hexdigest() != result["sha256"]
                        ):
                            raise Failed("计算结果校验失败，已停止取回")
                        t.data, t.result = data, result
                        return True
                    if action == "post":
                        # A lost response and "not found" can cause a second POST.
                        # Recheck the source on every send, including same-worker retries.
                        if validate_input and not await validate_input():
                            raise Failed("等待期间标注或设备已变更，请重新训练")
                        self.check(t)
                        t.phase = "sending"
                        state = await self.request(pk, link, ident, action, t.options, raw)
                    else:
                        state = await self.request(pk, link, ident, action)
                except HTTPException as exc:
                    if exc.status_code == 409 and action == "post" and not uncertain:
                        return False  # Explicit refusal before admission.
                    if exc.status_code == 404 and not ack and action == "status":
                        action = "post"  # Same peer + same id even if its response was lost.
                    elif exc.status_code >= 500:
                        if action == "post":
                            action, uncertain = "status", True
                    else:
                        raise Failed("无法确认原任务，已停止自动重试") from None
                    t.phase = "reconnecting"
                    await asyncio.sleep(delay)
                    delay = min(8, delay * 2)
                    continue
                self.check(t)
                if (
                    not isinstance(state, dict)
                    or state.get("id") != ident
                    or state.get("inputSha256") != t.digest
                ):
                    raise Failed("计算主机返回了不匹配的任务")
                ack = True
                phase = state["phase"]
                if phase == "failed":
                    if state.get("retryable") is True:
                        return False
                    raise Failed(str(state.get("message") or "计算失败，请检查输入")[:160])
                if phase == "ready":
                    result = state["result"]
                    if (
                        not isinstance(result, dict)
                        or not isinstance(result.get("sha256"), str)
                        or not re.fullmatch("[0-9a-f]{64}", result["sha256"])
                        or type(result.get("size")) is not int
                        or not 0 < result["size"] <= jobs.LIMIT
                        or ("plate" in t.options and result.get("plate") != int(t.options["plate"]))
                    ):
                        raise Failed("计算结果不完整，已停止取回")
                    t.phase, t.progress = "retrieving", 97
                    action = "download"
                    continue
                if phase not in ("checking", "slicing", "verifying", "training", "validating", "inferring"):
                    raise Failed("工作节点已停止处理")
                action, delay, t.phase = "status", POLL, phase
                progress = state.get("progress")
                if type(progress) is int and 0 <= progress <= 96:
                    t.progress = max(t.progress, progress)
                await asyncio.sleep(POLL)
        finally:
            if ack or uncertain or t.cancelled:
                try:
                    async with asyncio.timeout(5):
                        await self.request(pk, link, ident, "cancel")
                except (HTTPException, Failed, TimeoutError, OSError):
                    pass  # Worker owns a bounded TTL and expires independently.

    async def run(self, t, raw, consume, validate_input):
        tried = []
        start = time.monotonic()
        try:
            async with asyncio.timeout(DEADLINE):
                while True:
                    self.check(t)
                    rows = [(r, score(r)) for r in self.candidates(t.options, t.target)]
                    usable = [(r, s) for r, s in rows if s is not None]
                    if not usable:
                        if time.monotonic() - start > MAX_WAIT:
                            raise Failed("等待空闲主机超时，请稍后重试")
                        t.phase = "waiting"
                        await asyncio.sleep(POLL)
                        continue
                    row, _ = max(usable, key=lambda pair: (-tried.count(pair[0]["node"]), pair[1]))
                    t.node, t.worker = row["node"], row["name"]
                    t.attempts += 1
                    if await self.attempt(t, raw, validate_input):
                        break
                    if t.attempts >= MAX_ATTEMPTS:
                        raise Failed("计算主机多次失败或拒绝任务，请核对插件状态和可用资源")
                    tried.append(t.node)
                    t.phase, t.progress = "retrying", 0
                    await asyncio.sleep(POLL * t.attempts)
                self.check(t)
                if consume:
                    await consume(t)
                    t.data = None
                t.phase, t.progress = "ready", 100
        except (Aborted, asyncio.CancelledError):
            t.phase = "cancelled"
        except Failed as exc:
            t.phase, t.message = "failed", str(exc)
        except TimeoutError:
            t.phase, t.message = "failed", "任务超时，未向其他主机重复派发"
        except Exception:
            t.phase, t.message = "failed", "计算任务无法完成，请检查输入、连接和插件"
        finally:
            if t.phase != "ready":
                t.result, t.data = None, None
            t.expires = time.monotonic() + TTL
            self.prune()
            asyncio.get_running_loop().call_later(TTL, self.prune)

    def cancel(self, t):
        t.cancelled = True
        if t.expires is None and t.runner:
            t.runner.cancel()
        self.prune()

    async def close(self):
        self.closing = True
        pending = [t.runner for t in self.tasks.values() if t.runner]
        for t in list(self.tasks.values()):
            self.cancel(t)
        await asyncio.gather(*pending, return_exceptions=True)
        self.tasks.clear()

    def install(self, admin):
        import host_plugins as plugins
        import mesh

        def worker(req, ident):
            if mesh.TUNNEL not in req.scope or not ID.fullmatch(ident):
                raise HTTPException(404)

        @admin.post(WORK + "/{ident}")
        async def receive(ident: str, req: Request):
            worker(req, ident)
            opts = plugins.options_for(req, compute=True)
            return await self.plugins.submit(ident, req, opts, scheduled=True)

        @admin.get(WORK + "/{ident}")
        async def status(ident: str, req: Request):
            worker(req, ident)
            return self.plugins.lookup(req, ident, scheduled=True).public()

        @admin.get(WORK + "/{ident}/download")
        async def download(ident: str, req: Request):
            worker(req, ident)
            job = self.plugins.lookup(req, ident, scheduled=True)
            if job.phase != "ready" or not job.data:
                raise HTTPException(409)
            return Response(
                job.data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"}
            )

        @admin.post(WORK + "/{ident}/cancel")
        async def cancel(ident: str, req: Request):
            worker(req, ident)
            await mesh.settings_body(req, limit=64)
            self.plugins.lookup(req, ident, scheduled=True).cancelled = True
            self.plugins.prune()
            return {"ok": True}

        @admin.get("/manage/compute")
        async def current():
            self.prune()
            return dict(
                workers=self.plugins.choices(all_capabilities=True),
                jobs=[
                    dict(
                        id=t.id,
                        provider=t.options["provider"],
                        phase=t.phase,
                        worker=t.worker,
                        attempts=t.attempts,
                        progress=t.progress,
                    )
                    for t in self.tasks.values()
                ],
            )

        @admin.post(PREFIX + "/{ident}")
        async def schedule(ident: str, req: Request):
            options = plugins.options_for(req)
            if mesh.TUNNEL in req.scope and options["format"] != "mesh":
                raise HTTPException(403)
            if options["format"] == "mesh":
                body = await mesh.settings_body(req, limit=512)
                sha = body.get("sha256")
                if (
                    not self.room.files
                    or set(body) != {"sha256"}
                    or not isinstance(sha, str)
                    or not mesh.KEY.fullmatch(sha)
                ):
                    raise HTTPException(400, "请重新选择文件")
                if mesh.TUNNEL in req.scope:
                    source = await self.room.files.local(sha, owned=True)
                    if not source:
                        raise HTTPException(404)
                    raw = source[0]
                else:
                    raw = (await self.room.files.asset(sha, int(options["plate"]), "download")).body
                if sha256(raw).hexdigest() != sha:
                    raise HTTPException(409, "原件校验失败")
            else:
                raw = await new_jobs.read_upload(req, jobs.LIMIT)
            return self.launch(ident, options, raw).public()

        def slice_task(ident):
            t = self.lookup(ident)
            if "plate" not in t.options:
                raise HTTPException(404)
            return t

        @admin.get(PREFIX + "/{ident}")
        async def progress(ident: str):
            return slice_task(ident).public()

        @admin.get(PREFIX + "/{ident}/download")
        async def result(ident: str):
            t = slice_task(ident)
            if t.phase != "ready" or not t.data:
                raise HTTPException(409)
            return Response(
                t.data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"}
            )

        @admin.post(PREFIX + "/{ident}/cancel")
        async def stop(ident: str, req: Request):
            await mesh.settings_body(req, limit=64)
            self.cancel(slice_task(ident))
            return {"ok": True}
