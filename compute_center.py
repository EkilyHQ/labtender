"""A dashboard view of each paired scheduler. Only the origin counts a job."""
import asyncio
import json
import sqlite3
import time
from typing import Annotated, Literal

from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

import compute
import compute_policy as rules
import compute_profile
import view_cache

Capability = Literal["slice", "filament-analysis", "bed-train", "bed-infer"]
Points = Annotated[int, Field(ge=0, le=1000)]
Count = Annotated[int, Field(ge=0, le=10**9)]
Text = Annotated[str, Field(max_length=160)]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Estimate(Strict):
    queue: float = Field(ge=0)
    upload: float = Field(ge=0)
    compute: float = Field(ge=0)
    download: float = Field(ge=0)
    total: float = Field(ge=0)
    samples: Count


class Task(Strict):
    capability: Capability
    running: bool
    phase: Text
    waiting: Count = 0
    progress: int = Field(ge=0, le=100, default=0)
    worker: Text = ""
    count: int = Field(ge=1, le=10**7, default=1)
    reasons: list[Text] = Field(default_factory=list, max_length=8)
    minimum: Points | None = None
    relaxIn: Count | None = None
    nextMinimum: Points | None = None
    retryIn: Count | None = None
    estimate: Estimate | None = None


class Scores(Strict):
    version: Literal[1]
    single: Points
    multi: Points
    ai: Points


class Summary(Strict):
    measuredAt: int | None = Field(default=None, ge=0, lt=10**11)
    measuring: bool = False
    measureBlock: Text = ""
    node: str = Field(pattern=r"^[a-f0-9]{32}$")
    scores: Scores | None
    available: Points | None
    cpu: int | None = Field(ge=0, le=100)
    memory: Count | None
    capabilities: list[Capability] = Field(max_length=8)
    localOnly: bool
    current: Capability | None
    reason: Text
    tasks: list[Task] = Field(max_length=8)
    today: Count
    reused: Count
    warning: bool


def describe(t):
    waiting = int(t.age())
    args = {}
    if not t.claimed:
        threshold, remaining = t.policy.tier(waiting)
        if remaining:
            args.update(minimum=threshold, relaxIn=remaining,
                        nextMinimum=t.policy.tier(waiting + remaining)[0])
        elif threshold:
            args.update(minimum=threshold)
        if t.ready_at > time.monotonic():
            args.update(retryIn=max(1, int(t.ready_at - time.monotonic())))
    return Task(capability=t.capability, phase=t.phase, running=t.claimed, waiting=waiting,
                worker=t.worker[:160] if t.claimed else "", progress=t.progress,
                reasons=[(r["name"] + " · " + r["reason"] if r["name"] else r["reason"])[:160]
                         for r in t.reasons[:8]], estimate=t.estimate if t.claimed else None, **args)


def local(plugins):
    from host_plugins import PROVIDERS

    profile = plugins.scheduler.profile
    m = plugins.resources()
    tasks = [describe(t) for t in plugins.scheduler.tasks.values()
             if t.expires is None and not t.cancelled and t.phase != "ready"]
    current = None
    for item in plugins.items.values():
        if item.expires is None and not item.cancelled:
            current = PROVIDERS[item.options["provider"]].capability
            if not item.scheduled:
                tasks.append(Task(capability=current, phase=item.phase,
                                  running=True, progress=item.progress))
    service = plugins.analysis
    if service:
        # The active plate also exists in the durable queue until its result is committed.
        rest = service.pending - int(service.task is not None)
        if rest > 0:
            wait = max(0, int(time.time()) - service.oldest) if service.oldest else 0
            retry = max(0, (service.retry or 0) - int(time.time()))
            tasks.append(Task(capability="filament-analysis", phase="waiting", running=False,
                              count=rest, waiting=wait, retryIn=retry or None,
                              reasons=[service.message or "等待前面的分析完成"]))
    active = plugins.capabilities(local=True)
    capabilities = [a["capability"] for a in active]
    shared = [c for c in capabilities if c != "filament-analysis" or c in plugins.drivers]
    reasons = [rules.hard(row, PROVIDERS[row["id"]].policy)
               for row in active if row["capability"] in shared]
    reason = ("" if "" in reasons else reasons[0] if reasons else
              "只分析本机归档" if active else "未启用计算插件")
    if plugins.degraded or profile.measuring:
        reason = "主机计算设置不可用" if plugins.degraded else "正在测量性能"
    # Capacity is a CPU load-adjusted index, not a speed guarantee. Local-only
    # workers cannot contribute free slots to other studio members.
    available = None
    if m and profile.scores:
        benchmark = sum(profile.scores[k] for k in compute_profile.FIELDS) / 3
        available = 0 if reason or current else round(benchmark * (1 - m["cpu"] / 100))
    return Summary(node=plugins.room.identity["nodeId"], scores=profile.scores,
                   measuredAt=profile.measured_at, measuring=profile.measuring,
                   measureBlock=plugins.measure_reason(),
                   available=available, cpu=m and m["cpu"], memory=m and m["memory"],
                   capabilities=capabilities, current=current, reason=reason,
                   localOnly=plugins.analyzing and "filament-analysis" not in plugins.drivers,
                   tasks=tasks, today=profile.today, reused=service.reused if service else 0,
                   warning=profile.warning or plugins.degraded)


class Center:
    def __init__(self, plugins):
        self.plugins = plugins
        self.cache = {}
        self.pending = {}
        self.slots = asyncio.Semaphore(4)

    async def close(self):
        tasks = [task for _, _, task in self.pending.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def peer(self, peer, *, progressive=False):
        room = self.plugins.room
        info = {k: peer[k] for k in ("node", "name", "transport")}
        if not peer["connected"] or peer["changed"]:
            return dict(**info, status="offline")
        if peer.get("path"):
            info.update(path=peer["path"], via=peer.get("via"))
        if peer.get("via") and not room.compute_member(peer["node"]):
            return dict(**info, status="unsupported")
        pk = next((k for k, v in room.links.items() if v["node"] == peer["node"]), None)
        target = room.replica_target(pk) if pk else None
        if not target:
            return dict(**info, status="offline")
        relay = not isinstance(target, str)
        if relay:
            info.update(path=list(target.nodes), via=target.nodes[-2])
        if not relay and pk not in self.plugins.center_peers:
            return dict(**info, status="unsupported")
        link = room.links[pk]
        cache = self.cache.get(pk)
        if cache and cache[0] is link and cache[3] == target and time.monotonic() - cache[1] < 3:
            return dict(**info, **cache[2])
        # The scheduler and all dashboards share one request to this exact
        # installation and path. A slow worker cannot serialize other reads.
        pending = self.pending.get(pk)
        if pending and pending[0] is link and pending[1] == target:
            task = pending[2]
        else:
            if pending:
                pending[2].cancel()
            task = asyncio.create_task(self._fetch(pk, link, target))
            self.pending[pk] = link, target, task

            def done(completed):
                current = self.pending.get(pk)
                if current and current[2] is completed:
                    del self.pending[pk]
                if not completed.cancelled():
                    completed.exception()
            task.add_done_callback(done)
        await asyncio.wait([task], timeout=view_cache.PROGRESS_WAIT if progressive else None)
        if task.cancelled() or room.links.get(pk) is not link or room.replica_target(pk) != target:
            return dict(**info, status="offline")
        if not task.done():
            return dict(**info, status="refreshing")
        return dict(**info, **task.result())

    async def _fetch(self, pk, link, target):
        room = self.plugins.room
        relay = not isinstance(target, str)
        result = dict(status="unavailable")
        try:
            async with self.slots, asyncio.timeout(10 if relay else 4):
                if room.links.get(pk) is not link or room.replica_target(pk) != target:
                    return dict(status="offline")
                if relay:
                    import host_plugins
                    raw = await room.file_request(target, compute.SUMMARY, 262144, query="measurement=1&workers=1")
                    payload = json.loads(raw)
                    workers = host_plugins.public_capabilities(payload.pop("workers", []))
                    summary = Summary.model_validate(payload)
                else:
                    raw = await room.file_request(pk, compute.SUMMARY, 32768, query="measurement=1")
                    summary = Summary.model_validate_json(raw)
                if summary.node == link["node"]:
                    result = dict(status="online", summary=summary)
        except (HTTPException, ValueError, TypeError, AttributeError, TimeoutError, OSError, RecursionError) as exc:
            if isinstance(exc, HTTPException) and exc.status_code in (403, 404):
                result = dict(status="unsupported")
        if room.links.get(pk) is not link or room.replica_target(pk) != target:
            return dict(status="offline")
        if relay:
            if "summary" in result:
                self.plugins.relay_workers[pk] = link, target, time.monotonic(), workers
            else:
                self.plugins.relay_workers.pop(pk, None)
            self.plugins.scheduler.notify()
        self.cache[pk] = link, time.monotonic(), result, target
        return result

    async def refresh_workers(self):
        room = self.plugins.room
        members = room.studio.indirect()
        rows = [dict(node=m.node, name=m.name, transport=m.transport, connected=True,
                     changed=False, via=m.route.nodes[-2]) for m in members.values()
                if m.online and room.compute_member(m.node)]
        await asyncio.gather(*(self.peer(row) for row in rows))

    async def snapshot(self, *, progressive=False):
        p = self.plugins
        room = p.room
        for key in self.cache.keys() - room.links.keys():
            del self.cache[key]
        peers = room.topology()["peers"]
        owners = {v["node"]: (k, v) for k, v in room.links.items()}
        remote = await asyncio.gather(*(self.peer(row, progressive=progressive) for row in peers))
        # A pairing may have changed during another host's slow response.
        valid = {node for node, (k, v) in owners.items() if room.links.get(k) is v and room.replica_target(k)}
        remote = [h for h in remote if h["status"] not in ("online", "refreshing") or h["node"] in valid]
        identity = room.identity
        hosts = [dict(node=identity["nodeId"], name=identity.get("name") or "本机",
                      transport="local", status="online", summary=local(p)), *remote]
        return dict(hosts=hosts, limits=p.limits, editable=bool(p.limit_path and not p.degraded))


def install(plugins, admin):
    import mesh

    center = plugins.center = Center(plugins)
    measuring = set()

    def caller(req):
        if mesh.TUNNEL not in req.scope or req.scope.get("labtender.mcp"):
            raise HTTPException(404)
        return plugins.owner(req)

    # Register before the parameterized /work/{ident} job lookup.
    @admin.get(compute.SUMMARY)
    async def summary(req: Request):
        caller(req)
        result = local(plugins)
        if req.query_params.get("measurement") != "1":
            return result.model_dump(exclude={"measuredAt", "measuring", "measureBlock"})
        if not plugins.limits["offload"]:
            result.measureBlock = "该主机未开放远程计算"
        if req.query_params.get("workers") == "1":
            return dict(result.model_dump(), workers=plugins.capabilities() if plugins.limits["offload"] else [])
        return result

    async def run_measurement():
        if reason := plugins.measure_reason():
            raise HTTPException(409, reason)
        try:
            if not await plugins.scheduler.profile.measure(lambda: True):
                raise HTTPException(409, "正在测量")
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(409, "测量失败，请稍后重试") from None
        plugins.scheduler.notify()
        return {"node": plugins.room.identity["nodeId"], "ok": True}

    @admin.post(compute.MEASURE)
    async def receive_measurement(req: Request):
        body = await mesh.settings_body(req, limit=128)
        caller(req)
        if not plugins.limits["offload"] or body != {"node": plugins.room.identity["nodeId"]}:
            raise HTTPException(403)
        return await run_measurement()

    @admin.post("/manage/compute/measure")
    async def measure(req: Request):
        if mesh.TUNNEL in req.scope or req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        body = await mesh.settings_body(req, limit=128)
        room = plugins.room
        node = body.get("node")
        if len(body) != 1 or not isinstance(node, str) or not mesh.NODE.fullmatch(node):
            raise HTTPException(400, "目标主机无效")
        if node == room.identity["nodeId"]:
            return await run_measurement()
        matches = [k for k, v in room.links.items() if v["node"] == node]
        target = room.replica_target(matches[0]) if len(matches) == 1 else None
        if not target or (isinstance(target, str) and target not in plugins.center_peers):
            raise HTTPException(409, "需要在线且支持测量的计算主机")
        if node in measuring:
            raise HTTPException(409, "正在测量")
        measuring.add(node)
        pk = matches[0]
        try:
            async with asyncio.timeout(20):
                raw = await room.file_request(target, compute.MEASURE, 512, body=json.dumps(body).encode())
            if raw and json.loads(raw) == {"node": node, "ok": True}:
                return {"ok": True}
        except HTTPException as exc:
            if exc.status_code == 409:
                raise
        except (ValueError, TimeoutError, OSError):
            pass
        finally:
            measuring.discard(node)
            center.cache.pop(pk, None)
            plugins.relay_workers.pop(pk, None)
        raise HTTPException(502, "未确认测量结果，请查看上次测量时间")

    @admin.get(compute.WORK + "/plate/{digest}/{plate}/{version}")
    async def cached(req: Request, digest: str, plate: str, version: str):
        owner = caller(req)
        if (not plugins.analysis or not plugins.allow_analysis("lan")
                or not compute.CACHE.fullmatch(req.url.path)):
            raise HTTPException(404)
        try:
            options = dict(provider="filament-analysis", sha256=digest, plate=plate, version=version)
            service = plugins.analysis
            content = await asyncio.to_thread(service.ledger.cached, options,
                                              claiming=service.competing(options, owner[1]))
        except (ValueError, TypeError, RecursionError, sqlite3.Error):
            content = None
        if not content or owner != caller(req) or not plugins.allow_analysis("lan"):
            raise HTTPException(404)
        return Response(content, media_type="application/json")

    @admin.get("/manage/compute/center")
    async def view(req: Request):
        if mesh.TUNNEL in req.scope or req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        return await center.snapshot(progressive=view_cache.mode(req) == "first")

    @admin.post("/manage/compute/limits")
    async def limits(req: Request):
        if (mesh.TUNNEL in req.scope or req.scope.get("labtender.mcp")
                or not plugins.limit_path or plugins.degraded):
            raise HTTPException(403)
        try:
            settings = rules.limits(await mesh.settings_body(req, limit=512))
            if plugins.busy or any(t.claimed for t in plugins.scheduler.tasks.values()):
                raise HTTPException(409, "本机任务结束后再修改计算设置")
            plugins.persist(plugins.limit_path, settings)
        except ValueError:
            raise HTTPException(400, "请核对 CPU、内存和磁盘限制") from None
        except OSError:
            raise HTTPException(503, "无法保存计算设置") from None
        plugins.limits = settings
        plugins.scheduler.notify()
        return settings
