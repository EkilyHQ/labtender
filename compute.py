"""Origin-owned scheduling for installed, explicitly enabled, one-hop providers.

Workers never delegate. The origin retains the only copy of the input needed for
retries. A missing acknowledgement is not evidence that a worker stopped.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from urllib.parse import urlencode

import psutil
from fastapi import HTTPException, Request
from fastapi.responses import Response

import compute_policy as policy
import compute_profile
import extrusion_index
import jobs
import new_jobs

PREFIX = "/manage/compute/jobs"
WORK = "/manage/compute/work"
WORK_ID = re.compile(WORK + r"/[a-f0-9]{32}")
ID = re.compile(r"[a-f0-9]{32}")
CANCEL = re.compile(WORK_ID.pattern + "/cancel")
FETCH = re.compile(WORK_ID.pattern + "(?:/download)?")
MEASURE = WORK + "/measure"
SUMMARY = WORK + "/summary"
CACHE = re.compile(WORK + r"/plate/([0-9a-f]{64})/([1-9][0-9]{0,3})/([1-9][0-9]{0,5})")
TTL = 600
DEADLINE = 1200
POLL = 0.7
MAX_ATTEMPTS = 3
MAX_BACKOFF = 30
FORECAST_WINDOW = 10
BLOCKS = {"主机正在处理设备任务", "主机正在测量性能", "主机计算设置不可用", "主机正在传输文件"}


def permitted(method, path):
    return bool(
        (method == "POST" and (path == MEASURE or WORK_ID.fullmatch(path) or CANCEL.fullmatch(path)))
        or (method == "GET" and (FETCH.fullmatch(path) or path == SUMMARY or CACHE.fullmatch(path)))
    )


@lru_cache(maxsize=1)
def _sample_cpu(second):
    # Multiple dispatches in one tick must not reset one another’s sample interval.
    return min(100, round(psutil.cpu_percent()))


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
    bounds = {"version": 1, "cores": 1024, "cpu": 100, "memory": 2**24, "free": 2**30}
    if (
        not isinstance(info, dict)
        or any(type(info.get(k)) is not int or not 0 <= info[k] <= m for k, m in bounds.items())
        or info["version"] != 1
        or not info["cores"]
    ):
        return None
    result = {k: info[k] for k in bounds}
    if info.get("class") in ("board", "workstation", "other"):
        result["class"] = info["class"]
    if scores := compute_profile.public(info.get("profile")):
        result["profile"] = scores
    if "limits" in info:
        try:
            result["limits"] = policy.limits(info["limits"])
        except ValueError:
            return None
    return result


def compatible(row, options):
    if row["provider"] != options["provider"] or not public(row.get("compute")):
        return False
    if row["capability"] == "filament-analysis":
        return row.get("analysisVersion") == options["version"]
    if row["capability"] != "slice":
        return True
    return (options.get("format") != "mesh" or row["reslice"]) and any(
        p["model"] == options["model"] and ("diameter" not in options or p["diameter"] == options["diameter"])
        for p in row["presets"]
    )


def score(row):
    rule = policy.DEFAULTS[row["capability"]]
    if not policy.hard(row, rule):
        return policy.points(row, rule)[1]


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

    capability: str = ""
    policy: policy.Policy | None = None
    size: int = 0
    created: float = field(default_factory=time.monotonic)
    started: float | None = None
    reasons: list = field(default_factory=list)
    estimate: dict | None = None
    timing: dict = field(default_factory=dict)
    claimed: bool = False
    uncertain: bool = False
    ready_at: float = 0
    forecast_until: float = 0
    tried: list = field(default_factory=list)

    def age(self):
        return max(0, (self.started or time.monotonic()) - self.created)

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
            waiting=int(self.age()),
            reasons=self.reasons,
            estimate=self.estimate,
        )


class Aborted(Exception):
    pass


class Failed(Exception):
    pass


class SharedWorkPending(Exception):
    """An authenticated peer is already processing the same reusable input."""


class Scheduler:
    def __init__(self, plugins):
        self.plugins, self.room = plugins, plugins.room
        self.tasks = {}
        self.receipts = Receipts(
            plugins.path and plugins.path.with_name("compute-receipts.json"), plugins.persist
        )
        self.profile = compute_profile.Profile(
            plugins.path and plugins.path.with_name("compute-profile.json"), plugins.persist
        )
        self.wake = asyncio.Event()
        self.closing = False

    @property
    def pending(self):
        # An unclaimed plate is durably queued without any bytes in memory.
        return any(t.data is not None or (t.expires is None and (
            t.capability != "filament-analysis" or t.claimed)) for t in self.tasks.values())

    def notify(self):
        self.wake.set()
        self.wake = asyncio.Event()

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

    def launch(self, ident, options, raw, *, target=None, consume=None, validate_input=None,
               source=None, size=None, age=0):
        import host_plugins

        adapter = host_plugins.PROVIDERS[options["provider"]]
        capability, rule = adapter.capability, adapter.policy
        if source is None:
            size = len(raw)
            digest = sha256(raw).hexdigest()
        else:
            if capability != "filament-analysis":
                raise ValueError
            digest = options["sha256"]
        if not isinstance(ident, str) or not ID.fullmatch(ident) or not 0 < size <= jobs.LIMIT:
            raise HTTPException(400, "任务编号或计算输入无效")
        self.prune()
        if ident in self.tasks:
            item = self.lookup(ident)
            if (item.options, item.digest, item.target) != (options, digest, target):
                raise HTTPException(409, "同一编号的计算输入或选项已变更")
            return item
        active = [t for t in self.tasks.values() if t.expires is None]
        # One streamed analysis and one training slot cannot consume the two
        # foreground slots. Keep the same bound on downloadable slices.
        if rule.wait_timeout is None:
            full = any(t.capability == capability for t in active)
        else:
            full = sum(t.policy.wait_timeout is not None for t in active) >= 2
            full |= sum(t.data is not None for t in self.tasks.values()) >= 4
        if len(self.tasks) >= 6:
            for old in list(self.tasks.values()):
                if old.expires is not None and old.data is None:
                    del self.tasks[old.id]
                    break
        if self.closing or full or len(self.tasks) >= 6:
            raise HTTPException(409, "正在处理其他计算任务，请稍后重试")
        if target:
            try:
                self.peer(target)
            except Failed:
                raise HTTPException(409, "该计算主机未配对") from None
        if rule.wait_timeout is not None and not self.candidates(options, target):
            raise HTTPException(409, "没有启用对应插件且兼容的在线主机")
        self.receipts.reserve("origin", ident)
        task = self.tasks[ident] = Task(ident, options, digest, target, capability=capability,
                                        policy=rule, size=size, created=time.monotonic() - age)
        task.runner = asyncio.create_task(self.run(task, raw, consume, validate_input, source))
        task.runner.add_done_callback(
            lambda _: (
                self.tasks.pop(ident, None) if task.cancelled and self.tasks.get(ident) is task else None
            )
        )
        self.notify()
        return task

    @staticmethod
    def release_in(job, now):
        # Only predict jobs we dispatched and can observe. Ignore stalls,
        # unknown peers and stale estimates. A forecast never grants a slot.
        if (not job or not job.estimate or job.started is None or job.cancelled
                or job.phase in ("sending", "reconnecting", "retrying", "cancelled")):
            return None
        left = job.estimate["total"] - job.estimate["queue"] - (now - job.started)
        return left if 0 < left <= FORECAST_WINDOW else None

    def plan(self):
        """Choose the earliest finish in priority order, then claim only free slots."""
        now = time.monotonic()
        occupied = {t.node: t for t in self.tasks.values() if t.claimed}
        waiting = [t for t in self.tasks.values() if not t.cancelled and not t.claimed
                   and t.expires is None and t.ready_at <= now]
        rows = self.plugins.choices(all_capabilities=True)
        assignments = {}
        for t in sorted(waiting, key=lambda t: (-t.policy.priority_at(t.age()), t.created)):
            age = t.age()
            candidates, forecasts, reasons = [], [], []
            for row in rows:
                node = row["node"]
                if t.target and node != t.target or not compatible(row, t.options):
                    continue
                if t.capability == "filament-analysis" and not self.plugins.allow_analysis(row["transport"]):
                    reason = ("本机已暂停分析" if not self.plugins.analyzing else
                              "等待设备操作完成" if self.plugins.control_busy() else "本机已关闭归档外发")
                    reasons.append(dict(name=row["name"], reason=reason))
                    continue
                delay = 0
                if node in occupied:
                    reasons.append(dict(name=row["name"], reason="已有任务占用"))
                    delay = self.release_in(occupied[node], now)
                    if (not delay or t.forecast_until and now + delay > t.forecast_until + .05
                            or t.policy.wait_timeout and age + delay + POLL >= t.policy.wait_timeout):
                        continue
                projected = row | dict(busy=False) if delay else row
                ranked, reason = policy.rank(projected, t.policy, self.profile, t.size, age, age + delay)
                if reason:
                    if not delay:
                        reasons.append(dict(name=row["name"], reason=reason))
                    continue
                eta, points = ranked
                order = (t.tried.count(node), eta["total"], -points, node)
                (forecasts if delay else candidates).append((order, row, eta, delay))
            if not candidates:
                t.reasons = reasons or [dict(name="", reason="等待启用兼容插件的在线主机")]
                continue
            order, row, eta, _ = min(candidates, key=lambda c: c[0])
            if forecasts:
                future, preferred, _, delay = min(forecasts, key=lambda c: c[0])
                # A sub-second gain isn't worth waiting for a heartbeat.
                if future[0] <= order[0] and future[1] + max(1, POLL) < order[1]:
                    if not t.forecast_until:
                        t.forecast_until = now + FORECAST_WINDOW
                    t.reasons = [dict(name=preferred["name"],
                                      reason=f"约 {max(1, round(delay))} 秒后空闲，预计能更早完成")]
                    occupied[preferred["node"]] = None
                    continue
            occupied[row["node"]] = None
            assignments[t.id] = row, eta
            t.reasons = []
        return assignments

    async def acquire(self, t, source=None):
        delay = POLL
        while True:
            self.check(t)
            if t.target:
                self.peer(t.target)
            t.phase = "waiting"
            assignment = self.plan().get(t.id)
            if assignment:
                row, t.estimate = assignment
                t.node, t.worker = row["node"], row["name"]
                t.claimed = True
                return row
            # Even with every worker busy, a result produced while we were
            # waiting can be consumed without acquiring a compute slot.
            if source and await source.cached(claim=False):
                return None
            maximum = t.policy.wait_timeout
            if maximum is not None and t.age() >= maximum:
                raise Failed("等待空闲主机超时，请稍后重试")
            _, relax = t.policy.tier(t.age())
            timeout = min(delay, relax or delay, max(.01, maximum - t.age()) if maximum else delay)
            if t.forecast_until > time.monotonic():
                timeout = min(timeout, t.forecast_until - time.monotonic())
            try:
                await asyncio.wait_for(self.wake.wait(), timeout)
                delay = POLL
            except TimeoutError:
                delay = min(MAX_BACKOFF, delay * 2)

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
        sent = time.monotonic()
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
                        begin = time.monotonic()
                        data = await self.request(pk, link, ident, "download")
                        t.timing["download"] = time.monotonic() - begin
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
                            raise Failed("归档或共享条件已变更" if t.capability == "filament-analysis"
                                         else "等待期间标注或设备已变更，请重新训练")
                        self.check(t)
                        t.phase = "sending"
                        sent = time.monotonic()
                        t.uncertain = True
                        state = await self.request(pk, link, ident, action, t.options, raw)
                        t.timing["upload"] = time.monotonic() - sent
                    else:
                        state = await self.request(pk, link, ident, action)
                except HTTPException as exc:
                    if exc.status_code == 409 and action == "post" and not uncertain:
                        t.uncertain = False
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
                if phase in ("failed", "ready"):
                    t.uncertain = False
                if phase == "failed":
                    if state.get("retryable") is True:
                        return False
                    raise Failed(str(state.get("message") or "计算失败，请检查输入")[:160])
                if phase == "ready":
                    duration = state.get("seconds")
                    t.timing["seconds"] = (duration if type(duration) in (float, int) and 0 < duration <= DEADLINE
                                           else max(.001, time.monotonic() - sent - t.timing.get("upload", 0)))
                    result = state["result"]
                    if (
                        not isinstance(result, dict)
                        or not isinstance(result.get("sha256"), str)
                        or not re.fullmatch("[0-9a-f]{64}", result["sha256"])
                        or type(result.get("size")) is not int
                        or not 0 < result["size"] <= jobs.LIMIT
                        or (t.capability == "slice" and result.get("plate") != int(t.options["plate"]))
                        or (t.capability == "filament-analysis" and result["size"] > extrusion_index.MAX_BYTES)
                    ):
                        raise Failed("计算结果不完整，已停止取回")
                    t.phase, t.progress = "retrieving", 97
                    action = "download"
                    continue
                if phase not in ("checking", "slicing", "verifying", "training", "validating", "inferring", "analyzing"):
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

    async def run(self, t, raw, consume, validate_input, source):
        try:
            while True:
                row = await self.acquire(t, source)
                shared_wait = False
                try:
                    if row is None or source and await source.cached(claim=True):
                        self.check(t)
                        # Cache hits do not train the runtime estimator or get
                        # counted as a second completed computation.
                        t.phase, t.progress = "ready", 100
                        break
                    # Indefinite queueing does not consume a worker's runtime
                    # allowance. Once admitted, lost replies stay pinned.
                    async with asyncio.timeout(DEADLINE):
                        payload = await source.load(row) if source else raw
                        self.check(t)
                        if (not payload or len(payload) != t.size or sha256(payload).hexdigest() != t.digest):
                            raise Failed("计算输入与归档不符")
                        t.attempts += 1
                        t.started = time.monotonic()
                        t.timing = {}
                        try:
                            success = await self.attempt(t, payload, validate_input)
                        finally:
                            del payload
                        if success:
                            self.check(t)
                            if consume:
                                await consume(t)
                                t.data = None
                            t.phase, t.progress = "ready", 100
                            await self.profile.complete(t.node, t.options["provider"], row["transport"],
                                                        t.size, **t.timing)
                            break
                except SharedWorkPending:
                    shared_wait = True
                    t.reasons = [dict(name="", reason="配对主机正在分析同一盘，等待复用结果")]
                    t.phase, t.started = "waiting", None
                    t.ready_at = time.monotonic() + source.delay
                finally:
                    t.claimed = False
                    self.notify()
                if shared_wait:
                    await asyncio.sleep(source.delay)
                    continue
                if t.attempts >= MAX_ATTEMPTS:
                    raise Failed("计算主机多次失败或拒绝任务，请核对插件状态和可用资源")
                t.tried.append(t.node)
                t.phase, t.progress, t.started = "retrying", 0, None
                pause = POLL * 2 ** (t.attempts - 1)
                t.ready_at = time.monotonic() + pause
                await asyncio.sleep(pause)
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
            self.notify()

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
                        progress=t.progress, waiting=int(t.age()), reasons=t.reasons, estimate=t.estimate,
                    )
                    for t in self.tasks.values()
                ],
            )

        @admin.post(PREFIX + "/{ident}")
        async def schedule(ident: str, req: Request):
            return await submit(ident, req)

        @admin.post("/manage/studio/drafts/{ident}")
        async def save_draft(ident: str, req: Request):
            center = getattr(self.room, "center", None)
            if not center or not center.ready():
                raise HTTPException(409, "未开启工作室共享")
            center.local(req)
            return await submit(ident, req, draft=True)

        async def submit(ident, req, *, draft=False):
            from urllib.parse import unquote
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
                elif ((center := getattr(self.room, "center", None)) and center.ready()
                      and any(w["kind"] == "slice" and w["status"] == "done" and w["result"]["sha"] == sha
                              for _, w in center.work.listing())):
                    center.local(req)
                    try:
                        raw = await center.content.read(sha)
                    except ValueError:
                        raise HTTPException(503, "计算产物暂时无法读取") from None
                else:
                    raw = (await self.room.files.asset(sha, int(options["plate"]), "download")).body
                if sha256(raw).hexdigest() != sha:
                    raise HTTPException(409, "原件校验失败")
            else:
                raw = await new_jobs.read_upload(req, jobs.LIMIT)
            center = getattr(self.room, "center", None)
            if center and center.ready() and mesh.TUNNEL not in req.scope:
                from studio_plans import Conflict
                try:
                    name = unquote(req.headers.get("x-labtender-filename", ""))[:120]
                    if "/" in name or "\\" in name or not name.isprintable():
                        name = ""
                    center.local(req)
                    return await center.work.create(ident, options, raw, draft=draft, name=name,
                                                    target=req.headers.get("x-labtender-worker"))
                except Conflict as exc:
                    raise HTTPException(409, str(exc)) from None
            if draft or req.headers.get("x-labtender-worker") or req.headers.get("x-labtender-studio"):
                raise HTTPException(409, "工作室授权已变化，未保存或启动计算")
            return self.launch(ident, options, raw).public()

        def studio(ident, req):
            center = getattr(self.room, "center", None)
            if center and mesh.TUNNEL not in req.scope and center.work.get(ident):
                center.local(req)
                return center.work

        def slice_task(ident):
            t = self.lookup(ident)
            if t.capability != "slice":
                raise HTTPException(404)
            return t

        @admin.get(PREFIX + "/{ident}")
        async def progress(ident: str, req: Request):
            if work := studio(ident, req):
                return work.public(ident)
            return slice_task(ident).public()

        @admin.get(PREFIX + "/{ident}/download")
        async def result(ident: str, req: Request):
            if work := studio(ident, req):
                row = work.get(ident)
                if row["kind"] != "slice":
                    raise HTTPException(404)
                if row["status"] != "done":
                    raise HTTPException(409)
                try:
                    raw = await work.c.content.read(row["result"]["sha"])
                except (ValueError, OSError):
                    raise HTTPException(503, "计算产物暂时无法读取") from None
                if work.get(ident) is not row:
                    raise HTTPException(404)
                return Response(raw, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})
            t = slice_task(ident)
            if t.phase != "ready" or not t.data:
                raise HTTPException(409)
            return Response(
                t.data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"}
            )

        @admin.post(PREFIX + "/{ident}/cancel")
        async def stop(ident: str, req: Request):
            await mesh.settings_body(req, limit=64)
            if work := studio(ident, req):
                try:
                    await work.c.submit("compute", dict(id=ident, previous=work.get(ident)["attempt"], action="cancel"))
                except ValueError:
                    raise HTTPException(409, "请核对当前计算任务") from None
                return {"ok": True}
            self.cancel(slice_task(ident))
            return {"ok": True}
