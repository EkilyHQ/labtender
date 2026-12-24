"""Resumable pure slicing, shared training and filament analysis.

The original scheduler still handles admission, provider isolation and local
resource limits. The receipt is accepted only for the currently assigned
attempt. Neither saved drafts nor calculations can invoke printer operations.
"""
import asyncio
import hashlib
import io
import zipfile
import secrets
import time
from types import SimpleNamespace

from fastapi import HTTPException, Request
from starlette.datastructures import QueryParams

import compute
import compute_policy
import jobs
import mesh
import studio_members as sm
import studio_workloads as workloads
from studio_plans import Conflict, require

STALE = 45


class InvalidOutput(Conflict):
    pass


def verify_slice(raw, options):
    """Re-open the candidate as a new upload, independent of worker metadata."""
    import bambu_slicer
    import reprint
    plate = int(options["plate"])
    obj = jobs.Archive(io.BytesIO(raw), "slice.gcode.3mf", plate)
    plan = reprint.slice_plan(obj, uploaded=True)
    require(plan["model"].removeprefix("Bambu Lab ") == options["model"].removeprefix("Bambu Lab "))
    if "diameter" in options:
        require(all(d == float(options["diameter"]) for d in plan["nozzles"].values()))
    if "bed" in options:
        bed = bambu_slicer.BEDS[options["bed"]]
        require(plan["bed"] == reprint.PLATES.get(bed, bed))
    if options["format"] == "stl":
        filament, = plan["filaments"]
        require(filament["color"] == options["color"] and filament["profile"] == "GFA00")
    return dict(sha256=obj.info["sha256"], size=len(raw), plate=plate, seconds=obj.info.get("seconds"),
                grams=obj.info.get("grams"), preview=options["format"] == "mesh" and bool(obj.info["paths"]))


class Work:
    methods = set()

    def __init__(self, center):
        self.c = center
        self.active = {}
        self.sent = {}
        self.attempted = set()
        self.observed = {}

    def stop(self):
        for task in self.active.values():
            self.scheduler.cancel(task)
        self.active.clear()
        self.sent.clear()
        self.attempted.clear()
        self.observed.clear()

    def _observed_at(self, uid, row):
        # Only a newly accepted event can extend the local grace period.
        # A reboot starts one full period, irrespective of either wall clock.
        last = self.observed.get(uid)
        if not last or last[0] != row["_event"]:
            last = self.observed[uid] = (row["_event"], time.monotonic())
        return last[1]

    def _observe(self):
        for uid, row in self.c.state.compute.items():
            if row["status"] in ("waiting", "running"):
                self._observed_at(uid, row)
            else:
                self.observed.pop(uid, None)

    def changed(self):
        if not self.c.clean():
            self.stop()
        else:
            self._observe()

    def committed(self, cmd):
        if cmd["kind"] in ("compute", "pin"):
            self._observe()
        if cmd["kind"] in ("compute", "pin", "revoke", "retire", "catalog", "annotate", "organize", "seed"):
            for uid, t in list(self.active.items()):
                row = self.c.state.compute.get(uid, {})
                if (row.get("status") != "running" or not self.c.content.visible(row) or row.get("attempt") != t.id
                        or row.get("worker") != self.c.me):
                    self.active.pop(uid)
                    if t.expires is None:
                        self.scheduler.cancel(t)

    @property
    def scheduler(self):
        return self.c.room.plugins.scheduler

    @staticmethod
    def check(options):
        import host_plugins
        parsed = host_plugins.options_for(SimpleNamespace(query_params=QueryParams(options)), compute=True)
        driver = host_plugins.PROVIDERS[parsed["provider"]]
        require(parsed == options and driver.capability in workloads.KINDS)
        return driver.version

    async def create(self, ident, options, raw, *, draft=False, attachments=(), name="", target=None, samples=None):
        import host_plugins
        c = self.c
        version = self.check(options)
        require(compute.ID.fullmatch(ident) and 0 < len(raw) <= jobs.LIMIT)
        require(c.clean())
        requestor = c.channel
        if target is not None:
            require(sm.studio.NODE.fullmatch(target))
            target = next((k for k in c.state.active(c.log) if c.log.active[k]["node"] == target), None)
            require(target, "指定的主机尚未获得工作室共享授权")
        ref = dict(sha=hashlib.sha256(raw).hexdigest(), size=len(raw))
        kind = workloads.KINDS[host_plugins.PROVIDERS[options["provider"]].capability]
        if draft:
            require(kind == "slice")
            kind = "draft"
        require(not attachments or kind in ("slice", "draft"))
        intent = dict(input=ref, parameters=options, kind=kind, attachments=list(attachments), target=target,
                      version=version, name=name)
        if kind == "train":
            require(samples and len(raw) <= 1024**2)
            intent["samples"] = samples
        if kind == "analysis":
            require(ident == workloads.analysis_id(c.log.group, options))
        require(workloads.inputs_current(c.state, intent), workloads.STALE)
        def duplicate():
            prior = self.get(ident)
            if prior:
                require(all(prior.get(k) == v for k, v in intent.items()), "同一编号已用于另一份模型或参数")
                return True
        if duplicate():
            return self.public(ident)
        require(ref == await c.content.save(raw))
        if not c.state.streams:
            await c.content.protect(ref)
        for attachment in attachments:
            if c.state.streams:
                require(len(await c.content.read(attachment["sha"])) == attachment["size"])
            else:
                await c.content.protect(attachment)
        require(c.channel is requestor and c.clean())
        try:
            await c.submit("compute", dict(id=ident, action="create", **intent), op=sm.digest(
                [c.log.group, c.me, "calculation", ident])[:32])
        except Conflict:
            if not duplicate():
                raise
        c.wake.set()
        return self.public(ident)

    def get(self, ident):
        if self.c.ready() and (row := self.c.state.compute.get(ident)) and self.c.content.visible(row):
            return row

    def listing(self):
        if self.c.ready():
            for uid, row in self.c.state.compute.items():
                if self.c.content.visible(row):
                    yield uid, row

    def public(self, ident):
        row = self.get(ident)
        if not row:
            raise HTTPException(404)
        worker = self.c.log.active.get(row["worker"], {})
        return dict(id=ident, phase={"done": "ready", "running": "running"}.get(row["status"], row["status"]),
                    worker=worker.get("name", ""), node=worker.get("node", ""), progress=row["progress"],
                    attempts=row.get("count", 0), result=row.get("details"), inputSha256=row["input"]["sha"],
                    waiting=0, reasons=[], estimate=None, studio=True, name=row.get("name", ""),
                    message="计算未完成，请检查插件和输入" if row["status"] == "failed" else "")

    def candidates(self, row):
        c = self.c
        options = row["parameters"]
        import host_plugins
        adapter = host_plugins.PROVIDERS.get(options["provider"])
        if not adapter or adapter.version != row["version"]:
            return []
        rule = adapter.policy
        allowed = {c.log.active[k]["node"]: k for k in c.state.active(c.log)}
        candidates = []
        for cap in self.scheduler.candidates(options, None):
            worker = allowed.get(cap["node"])
            if (not worker or workloads.KINDS.get(cap["capability"]) != row["kind"]
                    or cap.get("pluginVersion") != row["version"]
                    or row.get("target") and worker != row["target"]):
                continue
            if row["kind"] == "analysis" and worker != row["source"]:
                # Local built-in analysis is not an opt-in to serve peers.
                if worker == c.me and options["provider"] not in c.room.plugins.drivers:
                    continue
            ranked, reason = compute_policy.rank(cap, rule, self.scheduler.profile, row["input"]["size"], 0, 0)
            if not reason:
                eta, points = ranked
                candidates.append((worker == row["worker"], eta["total"], -points, worker))
        return [k for _, _, _, k in sorted(candidates)]

    async def assign(self, uid, worker):
        c, row = self.c, self.get(uid)
        require(row and row["kind"] in workloads.KINDS.values() and worker in c.state.active(c.log))
        return await c.submit("compute", dict(action="assign", id=uid, worker=worker,
            attempt=secrets.token_hex(16), previous=row["attempt"]))

    async def finish(self, uid, attempt, raw, details):
        c, row = self.c, self.get(uid)
        require(row and row["worker"] == c.me and row["attempt"] == attempt and row["status"] == "running")
        require(isinstance(details, dict) and len(raw) == details.get("size")
                and hashlib.sha256(raw).hexdigest() == details.get("sha256")
                and self.check(row["parameters"]) == row["version"])
        if row["kind"] == "slice":
            require(details.get("plate") == int(row["parameters"]["plate"]))
        t = self.active.get(uid)
        require(t and t.id == attempt and t.phase == "ready" and t.options == row["parameters"]
                and t.digest == row["input"]["sha"] and t.data == raw and t.result == details)
        try:
            if row["kind"] == "slice":
                actual = await asyncio.to_thread(verify_slice, raw, row["parameters"])
            else:
                inputs = await c.content.read(t.digest) if row["kind"] == "train" else None
                actual = await asyncio.to_thread(workloads.verify, raw, row["parameters"], inputs)
        except (ValueError, OSError, TypeError, KeyError, LookupError, RuntimeError, zipfile.BadZipFile):
            raise InvalidOutput("计算产物与输入或参数不符") from None
        require(actual["sha256"] == details["sha256"] and self.get(uid) is row)
        details = dict(actual, warning=details.get("warning") is True)
        ref = await c.content.save(raw)
        if not c.state.streams:
            await c.content.protect(ref)
        require(self.get(uid) is row and row["attempt"] == attempt)
        await c.submit("compute", dict(id=uid, previous=attempt, action="finish", result=ref, details=details))

    async def execute(self, uid, row):
        c = self.c
        t = self.active.get(uid)
        if t is None:
            # After worker death the original attempt may have run. Do not
            # resume its process or reuse its receipt. Claim a fresh attempt.
            if (row["attempt"] in self.attempted or c.vault.get("work", row["attempt"])):
                return
            require(self.check(row["parameters"]) == row["version"])
            if (row["kind"] == "analysis" and row["source"] != c.me
                    and row["parameters"]["provider"] not in c.room.plugins.drivers):
                return
            raw = await c.content.read(row["input"]["sha"])
            require(row is self.get(uid) and c.clean())
            c.vault.put("work", row["attempt"], True)
            self.attempted.add(row["attempt"])
            async def valid():
                current = self.get(uid)
                return bool(c.clean() and current and current["attempt"] == row["attempt"]
                            and current["status"] == "running" and current["worker"] == c.me)
            try:
                t = self.scheduler.launch(row["attempt"], row["parameters"], raw,
                                          target=c.log.active[c.me]["node"], validate_input=valid)
            except HTTPException:
                # Admission failed before a runner existed. The next tick may
                # retry this local preparation, never a submitted operation.
                self.attempted.discard(row["attempt"])
                c.vault.drop("work", row["attempt"])
                raise
            self.active[uid] = t
            t.runner.add_done_callback(lambda _: c.wake.set())
        if t.phase == "ready" and t.data and t.result:
            try:
                await self.finish(uid, t.id, t.data, t.result)
            except InvalidOutput:
                if self.get(uid) is row:
                    await c.submit("compute", dict(id=uid, previous=t.id, action="failed"))
        elif t.phase in ("failed", "cancelled"):
            await c.submit("compute", dict(id=uid, previous=t.id, action="failed"))
        elif time.monotonic() - self.sent.get(uid, 0) > 12:
            await c.submit("compute", dict(id=uid, previous=t.id, action="progress",
                progress=max(row["progress"], min(99, t.progress)), checkpoint=t.phase))
            self.sent[uid] = time.monotonic()

    async def tick(self):
        c, channel = self.c, self.c.channel
        for uid, row in list(self.listing()):
            if c.channel is not channel or not c.clean():
                return
            if row["kind"] == "draft" or row["status"] not in ("waiting", "running"):
                continue
            try:
                if row["worker"] == c.me and row["status"] == "running":
                    await self.execute(uid, row)
                if row is not self.get(uid):
                    continue
                observed = self._observed_at(uid, row)
                stale = time.monotonic() - observed > STALE
                if not (row["status"] == "waiting" or stale or row["worker"] in c.state.banned):
                    continue
                candidates = self.candidates(row)
                coordinator = next((k for k in c.state.joined if k in c.state.active(c.log)
                                    and (k == c.me or c.progress.get(k) == c.state.slot)), c.me)
                # Only this member may be able to see an eligible worker.
                # After one grace period allow another proposer. Competing
                # assignments still compare the preceding attempt atomically.
                if candidates and (coordinator == c.me or stale):
                    await self.assign(uid, candidates[0])
            except (HTTPException, Conflict, OSError, KeyError, ValueError):
                # A missing block or an incompatible worker cannot block
                # unrelated jobs. The attempt and last checkpoint stay durable.
                continue

    def diagnostics(self):
        return dict(work=[self.public(k) for k, _ in self.listing()])

    def install(self, admin):
        @admin.post("/manage/studio/drafts/{ident}/start")
        async def resume(ident: str, req: Request):
            c = self.c
            c.local(req)
            data = await mesh.settings_body(req, limit=512)
            try:
                row = self.get(ident)
                require(row and row["kind"] == "draft" and row["status"] == "saved"
                        and data == {"input": row["input"]["sha"], "version": row["version"]})
                require(self.check(row["parameters"]) == row["version"], "插件版本已变化，请先核对设置")
                for ref in [row["input"], *row["attachments"]]:
                    await c.content.read(ref["sha"])
                    if not c.state.streams:
                        await c.content.protect(ref)
                await c.submit("compute", dict(id=ident, action="start", previous=None, **data))
                c.wake.set()
                return self.public(ident)
            except (Conflict, TypeError, KeyError) as exc:
                raise HTTPException(409, str(exc) if isinstance(exc, Conflict) else "草稿已变化，请重新核对") from None

        @admin.get("/manage/studio/inputs/{ident}/{part}")
        async def download(ident: str, part: int, req: Request):
            import reprint
            self.c.local(req)
            row = self.get(ident)
            if not row or row["kind"] not in ("draft", "slice") or not 0 <= part <= len(row["attachments"]):
                raise HTTPException(404)
            ref = [row["input"], *row["attachments"]][part]
            try:
                raw = await self.c.content.read(ref["sha"])
            except Conflict:
                raise HTTPException(503, "暂时无法读取原件") from None
            if self.get(ident) is not row:
                raise HTTPException(404)
            ext = ".stl" if row["parameters"]["format"] == "stl" else ".3mf"
            return reprint.download(raw, ("model-" + ref["sha"][:8] + ext) if not part
                                    else "attachment-" + ref["sha"][:8])

        @admin.post("/manage/studio/drafts")
        async def draft(req: Request):
            c = self.c
            c.local(req)
            data = await mesh.settings_body(req)
            try:
                require(c.ready() and set(data) == {"id", "sha256", "parameters", "attachments"}
                        and len(data["attachments"]) <= 16)
                require(isinstance(data["attachments"], list) and c.state.reusable(data["sha256"])
                        and all(c.state.reusable(k) for k in data["attachments"]))
                entries, channel = c.state.shared_files(), c.channel
                raw = await c.content.read(data["sha256"])
                require(c.channel is channel and c.state.reusable(data["sha256"]))
                return await self.create(data["id"], data["parameters"], raw, draft=True,
                                         attachments=[entries[k] for k in data["attachments"]])
            except (Conflict, KeyError, ValueError, TypeError):
                raise HTTPException(409, "无法保存草稿，请核对参数、原件和附件") from None
