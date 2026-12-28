"""Studio queue cutover, immutable task IDs and guarded physical attempts."""
import asyncio
import contextlib
import hashlib
import io
import json
import secrets
import sqlite3
import time
import zipfile

from fastapi import HTTPException, Request

import jobs
import photo_print
import mesh
from print_history import ACTIVE, QueueConflict
from telemetry import fresh_sample, prompt_sound
import reprint
import studio_members as sm
import studio_queue_view
from studio_content import MISSING
from studio_plans import FROZEN, Conflict, HOLD, LOCKED, SHA, expected, majority, public_queue, require

CHANGED = "原队列或成员已变化，请重新核对"
CHECK = "需要核对工作室执行记录，请勿重复发送"
NO_ORIGIN = "请先连接并核对所有原队列，核对完成前不会切换"
INVALID = sm.INVALID + (OSError, LookupError, sqlite3.Error, zipfile.BadZipFile, QueueConflict, HTTPException)


def item_for(obj, plan, *, history=None, task=None, attachments=None):
    # Convert integer nozzle keys to JSON strings before signing. A reload
    # cannot change the ordering or SHA of a multi-tool plan.
    limits = json.loads(sm.canonical(plan))
    return dict(task=task or reprint.Reprints.queued_fields(obj, None)["task"],
                filename=obj.info["filename"], seconds=obj.info.get("seconds"),
                plate=obj.info["plate"], file=dict(sha=obj.info["sha256"], size=obj.info["size"]),
                limits=limits, attachments=attachments or [], history=history)


def snapshot(proof):
    return sm.digest({k: v for k, v in proof.items() if k not in ("signature", "frozen")})


def exact_entry(plan, entry):
    for row in plan["items"]:
        if row["id"] == entry:
            return row
    raise QueueConflict(CHANGED)


class Tasks:
    methods = {"scan", "freeze", "frozen-copy", "restore-frozen"}

    def __init__(self, center):
        self.c = center
        self.path = center.root / "frozen.json"
        self.guards = {}
        self.corrupt = False
        self.views = {}
        self.cutover = asyncio.Lock()
        self.checkpoints = {}
        self.controls = {}
        try:
            if self.path.exists():
                rows = json.loads(self.path.read_bytes())
                sm.require(all(SHA.fullmatch(key) and SHA.fullmatch(row["group"])
                               for key, row in rows.items()))
                self.guards = rows
        except INVALID:
            self.corrupt = True

    def stop(self):
        self.views.clear()
        self.controls.clear()
        self.checkpoints.clear()

    def changed(self):
        self.views.clear()
        c = self.c
        if not c.ready() or self.corrupt:
            return
        # A member enrolled after cutover never participated in freeze. Its
        # local legacy endpoints must stay fenced after losing membership too.
        guards = dict(self.guards)
        for key, plan in c.state.plans.items():
            if plan["migrated"] and key not in guards:
                guards[key] = dict(group=c.log.group, device=c.devices.configured().get(key, {}).get("id", ""),
                                   revision=plan["revision"], imported=True)
        if guards != self.guards:
            try:
                c.room.persist(self.path, guards)
                self.guards = guards
            except OSError:
                self.corrupt = True
                raise
        self.guard_lights()

    def guard_lights(self):
        # Capturing a bed photo must never implicitly switch on the light
        # while a shared device is waiting for its queue to be reconciled.
        for p in self.c.printers:
            key = self.key(p.info["id"])
            if key and (key in self.guards or self.c.consent):
                p.studio_guarded = True

    def committed(self, cmd):
        if cmd["kind"] in ("profile", "revoke", "retire", "admit", "council", "migrate"):
            self.changed()

    def key(self, device):
        return self.c.devices.local_key(device) or next((k for k, g in self.guards.items()
                                                        if g["device"] == device), None)

    def governed(self, device):
        key = self.key(device)
        c = self.c
        if self.corrupt:
            raise QueueConflict(CHECK)
        return key if key and (key in self.guards or key in c.devices.dynamic
                               or c.state and key in c.state.plans and c.state.plans[key]["migrated"]) else None

    def execution(self, device):
        # Editing a legacy queue remains possible until explicit cutover.
        # A shared connection is never permission to use a local-only lock.
        try:
            if key := self.governed(device):
                self.plan(device)
                return key
        except QueueConflict as exc:
            raise HTTPException(409, str(exc)) from None
        if self.c.consent and self.key(device):
            raise HTTPException(409, LOCKED)

    def plan(self, device):
        if key := self.governed(device):
            c = self.c
            plan = c.state.plans.get(key) if c.ready() else None
            if not plan or not plan["migrated"] or (key in self.guards and self.guards[key]["group"] != c.log.group):
                raise QueueConflict(LOCKED)
            return plan

    def read(self, device, entry):
        plan = self.plan(device)
        row = exact_entry(plan, entry)
        sha = row["file"]["sha"]
        try:
            raw = self.c.vault.read(sha)
            obj = jobs.Archive(io.BytesIO(raw), row["filename"], row["plate"])
            require(obj.info["sha256"] == sha and row["file"]["size"] == len(raw), MISSING)
            # Historic archives can predate the stricter upload schema. Bind that
            # provenance to this exact certified slice, plate and constraints.
            if row.get("history"):
                source, generation, record = row["history"]
                require(SHA.fullmatch(source) and sm.studio.NODE.fullmatch(generation)
                        and type(record) is int and record > 0 and obj.info["plate"] == row["plate"]
                        and row["limits"] == json.loads(sm.canonical(reprint.slice_plan(obj))))
                obj.studio_history = True
            return obj
        except INVALID:
            raise QueueConflict(MISSING) from None

    def legacy(self, device):
        if self.governed(device):
            raise QueueConflict("原队列已冻结，请到工作室任务中心核对")

    def frozen_source(self, device):
        c = self.c
        if self.corrupt or not c.ready():
            return False
        key = self.key(device)
        guard = self.guards.get(key, {})
        return bool(guard.get("group") == c.log.group and guard.get("device") == device
                    and guard.get("inventory") and not c.state.plans.get(key, {}).get("migrated"))

    def scan_local(self, key):
        c = self.c
        require(c.clean() and key in c.state.devices)
        configured = c.devices.configured()
        device = configured.get(key, {}).get("id", "")
        names = studio_queue_view.legacy_bindings(c, configured)
        # Another endpoint of this same printer can still owe a receipt.
        # Only unrelated, uniquely identified paths can be excluded.
        mapped = {name for name, owner in names.items() if owner and (owner != key or name == device)}
        gen, queue, pending = c.history.studio_source(device, mapped=mapped, observations=c.devices.observed_runs())
        if device and names.get(device) != key:
            pending.append(dict(kind="unmapped"))
        if c.state.devices[key]["kind"] == "photo":
            pending.extend(c.history.pending_photo(key))
        if not device and c.me in c.state.devices[key].get("aliases", {}):
            pending.append(dict(kind="unreported"))
        prior = studio_queue_view.inventory_record(c.state, c.me, key)
        if prior and "photoReceipts" in prior["value"]:
            evidence = prior["value"]
            pending.extend(studio_queue_view.unsettled_photos(c.state, c.me, evidence, pending))
            if (evidence["generation"], evidence["device"]) != (gen, device) and (
                    evidence["photoReceipts"] or evidence["dispatching"]):
                pending.append(dict(kind="unreported"))
            prior = None
        originals = {}
        if prior:
            evidence = prior["value"]
            previous = evidence["queue"]
            same = previous["generation"] == gen and evidence["device"] == device
            if same:
                originals = evidence["originals"]
            if (not same and (previous["items"] or evidence.get("pending") != [] or evidence.get("dispatching"))
                    or same and (queue["revision"] < previous["revision"] or
                       queue["revision"] == previous["revision"] and
                       studio_queue_view.clean_queue(dict(queue, generation=gen)) != previous)):
                pending.append(dict(kind="unreported"))
        items, missing, copies = [], [], []
        for row in queue["items"]:
            entry, record = row["id"], row.get("record")
            uid = sm.digest([c.log.group, c.me, gen, key, device, entry])
            try:
                asset = originals.get(str(entry))
                sha = row["sha256"]
                if asset:
                    require(sha is None or sha == asset["sha"], CHANGED)
                    sha = asset["sha"]
                require(sha and sha not in c.state.directory.retired, MISSING)
                try:
                    obj = (c.history.archived(record, device=device) if record is not None else
                           c.history.legacy_upload(device, entry))
                except INVALID:
                    # Only the certified digest for this exact generation,
                    # device and entry may stand in for the missing upload.
                    require(asset and sha in c.content.entries(), MISSING)
                    obj = jobs.Archive(io.BytesIO(c.vault.read(sha)), asset["filename"], row["plate"])
                require(obj.info["plate"] == row["plate"] and sha == obj.info["sha256"])
                plan = reprint.slice_plan(obj, uploaded=record is None)
                item = item_for(obj, plan, task=row["task"], history=[c.me, gen, record] if record else None)
                items.append(dict(id=entry, taskId=uid, item=item))
                copies.append(obj)
            except INVALID:
                missing.append(dict(id=entry, taskId=uid, name=row.get("task", "")))
        return dict(by=c.me, group=c.log.group, generation=gen, device=device, membership=c.log.version,
                    epoch=c.state.epoch, physical=key, items=items, revision=queue["revision"],
                    pending=pending, missing=missing), copies

    async def inventory(self, key, expected_hash=None):
        c = self.c
        channel = c.channel
        async with c.lock:
            require(c.clean() and not self.corrupt and not c.reprints.dispatching, CHECK)
            require(key in c.state.devices and not c.state.plans.get(key, {}).get("migrated"), CHANGED)
            row, copies = await asyncio.to_thread(self.scan_local, key)
            require(channel is c.channel and row["epoch"] == c.state.epoch, CHANGED)
            if expected_hash is not None:
                require(not row["pending"] and not row["missing"] and snapshot(row) == expected_hash, CHANGED)
                if key in self.guards:
                    require(self.guards[key]["group"] == c.log.group, CHECK)
                self.guards[key] = dict(group=c.log.group, device=row["device"], revision=row["revision"],
                                        inventory=expected_hash, generation=row["generation"])
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                c.room.persist(self.path, self.guards)
                for p in c.printers:
                    if self.key(p.info["id"]) == key:
                        p.studio_guarded = True
                c.reprints.tickets = {t: v for t, v in c.reprints.tickets.items()
                                      if self.key(v.printer.info["id"]) != key}
        if expected_hash is not None:
            for obj in copies:
                ref = await c.content.save(obj.buf.getvalue())
                await c.content.protect(ref)
            current, _ = await asyncio.to_thread(self.scan_local, key)
            require(channel is c.channel and snapshot(current) == expected_hash and not current["pending"], CHANGED)
        return sm.signed(c.channel.signer, FROZEN, dict(row, frozen=expected_hash is not None))

    async def receive(self, who, method, body):
        require(body["epoch"] == self.c.state.epoch)
        if method == "frozen-copy":
            self.remember_freeze(body)
            return dict(saved=True)
        if method == "restore-frozen":
            return await self.restore_frozen(who, body)
        if method == "freeze":
            require(body["confirmed"] is True and SHA.fullmatch(body["snapshot"]))
        return await self.inventory(body["physical"], body.get("snapshot") if method == "freeze" else None)

    async def archived(self, key, stamps=None):
        """Prepare the exact archived slices without contacting their former host."""
        c = self.c
        channel, epoch = c.channel, c.state.epoch
        rows = []
        archives = studio_queue_view.departed(c.state, key)
        for who in sorted(c.state.banned.intersection(c.state.legacy_actors.get(key, set()))):
            proof = c.vault.get("queue-freeze", key + "/" + who)
            if studio_queue_view.freeze_conflict(c.state, key, who, proof):
                row = archives.setdefault(who, dict(by=who, generation=None, revision=0,
                                                    device="", archive=None, pending=[], items=[]))
                row["pending"].append(dict(kind="freeze-conflict"))
        for who, source in archives.items():
            items, missing = [], []
            for entry in source["items"]:
                try:
                    require(entry["file"] and entry["filename"], MISSING)
                    raw = await c.content.read(entry["file"]["sha"])
                    require(len(raw) == entry["file"]["size"], MISSING)
                    def inspect_slice():
                        obj = jobs.Archive(io.BytesIO(raw), entry["filename"], entry["plate"])
                        require(obj.info["sha256"] == entry["file"]["sha"] and obj.info["plate"] == entry["plate"])
                        plan = reprint.slice_plan(obj, uploaded=entry["history"] is None)
                        return item_for(obj, plan, history=entry["history"], task=entry["task"])
                    item = await asyncio.to_thread(inspect_slice)
                    items.append(dict(id=entry["id"], taskId=entry["taskId"], item=item))
                except INVALID:
                    missing.append(dict(id=entry["id"], name=entry["task"], taskId=entry["taskId"],
                                        sha=(entry["file"] or {}).get("sha")))
            row = dict(source, items=items, missing=missing, group=c.log.group, membership=c.log.version,
                       physical=key, epoch=epoch)
            require(c.channel is channel and c.clean() and c.state.epoch == epoch, CHANGED)
            if stamps is not None:
                require(not missing and not row["pending"] and stamps.get(who) == snapshot(row), CHANGED)
                for entry in items:
                    owners = await c.content.protect(entry["item"]["file"])
                    require(len(owners) >= 2, "已移除主机的排队原件还需要第二份已验证副本")
            rows.append(row)
        return rows

    def frozen_receipt(self, key, who):
        """Reuse only a completed signed freeze, never a previous read."""
        c = self.c
        row = c.vault.get("queue-freeze", key + "/" + who)
        if (not row or row["membership"] != c.log.version or row["epoch"] != c.state.epoch
                or row["group"] != c.log.group or row["physical"] != key or row["by"] != who):
            return
        sm.verify(who, FROZEN, row)
        require(row["frozen"] is True and not row["pending"] and not row["missing"]
                and c.state.authorized(who) and who in c.log.active, CHANGED)
        return row

    def remember_freeze(self, row):
        """Keep evidence for this physical queue, without granting execution."""
        c, key, who = self.c, row["physical"], row["by"]
        require(c.clean() and row["group"] == c.log.group and row["membership"] == c.log.version
                and row["epoch"] == c.state.epoch and key in c.state.devices
                and not c.state.plans.get(key, {}).get("migrated")
                and c.state.authorized(who) and who in c.log.active and row["frozen"] is True
                and not row["pending"] and not row["missing"], CHANGED)
        sm.verify(who, FROZEN, row)
        previous = self.frozen_receipt(key, who)
        require(not previous or snapshot(previous) == snapshot(row), CHANGED)
        c.vault.put("queue-freeze", key + "/" + who, row)

    async def copy_freeze(self, row):
        # The requester itself can be lost before the journal decision.
        # Survivors retain the original signer's statement, never a new vote.
        self.remember_freeze(row)
        c = self.c
        peers = c.state.active(c.log) - {c.me, row["by"]}
        await asyncio.gather(*(c.call(k, "frozen-copy", row, timeout=2) for k in peers))

    async def restore_frozen(self, who, body):
        # A queue upload need not have reached the public file index yet.
        # Only push the named frozen file back to the authenticated requester.
        c, key = self.c, body["physical"]
        require(key in c.state.devices and not c.state.plans.get(key, {}).get("migrated"), CHANGED)
        proof = self.frozen_receipt(key, body["source"])
        require(proof and snapshot(proof) == body["snapshot"], CHANGED)
        ref = body["ref"]
        require(ref["sha"] not in c.state.directory.retired and any(
            ref in (entry["item"]["file"], *entry["item"]["attachments"])
            for entry in proof["items"]), MISSING)
        return dict(restored=c.vault.has(ref["sha"]) and await c.content.send(who, ref))

    async def recheck_originals(self, row):
        """A previous freeze proves the old writer stopped, not that the bytes survived."""
        c = self.c
        for entry in row["items"]:
            item = entry["item"]
            for ref in (item["file"], *item["attachments"]):
                require(ref["sha"] not in c.state.directory.retired, MISSING)
                if not c.vault.has(ref["sha"]) and c.content.entries().get(ref["sha"]) == ref:
                    with contextlib.suppress(Conflict):
                        await c.content.fetch(ref)
                if not c.vault.has(ref["sha"]):
                    body = dict(source=row["by"], physical=row["physical"], epoch=row["epoch"],
                                snapshot=snapshot(row), ref=ref)
                    for k in c.state.active(c.log) - {c.me, row["by"]}:
                        await c.call(k, "restore-frozen", body, timeout=180)
                        if c.vault.has(ref["sha"]):
                            break
                require(c.vault.has(ref["sha"]), MISSING)
                await c.content.check(ref)
                await c.content.protect(ref)

    async def sources(self, key, stamps=None, *, inspect=False):
        c = self.c
        require(c.clean() and key in c.state.devices
                and (inspect and stamps is None or c.state.active(c.log) == set(c.log.active)), NO_ORIGIN)
        channel = c.channel
        epoch = c.state.epoch
        async def fetch(who):
            stamp = stamps.get(who) if stamps else None
            frozen = self.frozen_receipt(key, who) if who != c.me else None
            if frozen:
                result = frozen
            elif who == c.me:
                result = await self.inventory(key, stamp)
            else:
                data = dict(physical=key, epoch=epoch, snapshot=stamp, confirmed=bool(stamp))
                result = await c.call(who, "freeze" if stamp else "scan", data, timeout=180 if stamp else 15)
            require(channel is c.channel and result and result["by"] == who and result["epoch"] == epoch
                    and result["membership"] == c.log.version and result["physical"] == key
                    and result["group"] == c.log.group, NO_ORIGIN)
            sm.verify(who, FROZEN, result)
            if stamp:
                require(snapshot(result) == stamp and result["frozen"] is True
                        and not result["missing"] and not result["pending"], CHANGED)
                if frozen:
                    await self.recheck_originals(result)
                else:
                    await self.copy_freeze(result)
            return result
        async def one(who):
            if not inspect:
                return await fetch(who)
            if c.state.authorized(who):
                try:
                    return await fetch(who)
                except INVALID:
                    pass

        members = sorted(c.log.active, key=lambda who: c.log.active[who]["node"])
        archives = await self.archived(key, stamps)
        # Keep receipts from reachable writers even when a different source
        # disconnects mid-cutover. Do not leave background freezes running
        # after reporting an error to the owner.
        rows = await asyncio.gather(*(one(who) for who in members), return_exceptions=True)
        for row in rows:
            if isinstance(row, BaseException):
                raise row
        require(channel is c.channel and c.clean() and epoch == c.state.epoch, CHANGED)
        return sorted([r for r in rows if r] + archives, key=lambda r: c.log.cards[r["by"]]["node"])

    async def preview(self, key):
        rows = await self.sources(key, inspect=True)
        stamps = {row["by"]: snapshot(row) for row in rows}
        waiting = [sm.summary(card)["name"] for who, card in self.c.log.active.items() if who not in stamps]
        waiting.extend(sm.summary(self.c.log.cards[row["by"]])["name"] for row in rows
                       if any(p.get("kind") == "unreported" for p in row["pending"]))
        self.views.pop(key, None)
        token = None
        if not waiting and not any(row["missing"] or row["pending"] for row in rows):
            token = sm.digest(stamps)
            self.views[key] = token, stamps
        return dict(physical=key, snapshot=token, waiting=waiting, sources=[dict(
            **sm.summary(self.c.log.cards[row["by"]]), revision=row["revision"],
            items=[dict(**item["item"], taskId=item["taskId"]) for item in row["items"]],
            pending=row["pending"], missing=row["missing"]) for row in rows])

    def remaining(self):
        state = self.c.state
        return sorted(k for k in state.devices if not state.plans.get(k, {}).get("migrated"))

    async def review_all(self):
        c = self.c
        require(c.clean() and c.state.streams, NO_ORIGIN)
        channel, epoch, keys = c.channel, c.state.epoch, self.remaining()
        plans = []
        for k in keys:
            review = await self.preview(k)
            require(channel is c.channel and c.clean() and epoch == c.state.epoch and self.remaining() == keys, CHANGED)
            info = c.state.devices[k]
            plans.append(dict(review, name=info["name"], kind=info["kind"]))
        return dict(plans=plans)

    async def prepare_cutover(self, key, token, order):
        require(self.views.get(key, (None,))[0] == token and token, CHANGED)
        stamps = self.views[key][1]
        state = self.c.state
        if state.banned.intersection(state.legacy_actors.get(key, set())):
            voters = await self.c.qualified_voters(state.voters, feature="recovery")
            require(majority(state.voters, voters), "暂时没有足够的成员可以核对离线原队列，旧入口未切换")
        preview = await self.sources(key)
        require(set(stamps) == {r["by"] for r in preview} and
                all(stamps.get(r["by"]) == snapshot(r) and not r["pending"] and not r["missing"]
                    for r in preview), CHANGED)
        groups = [[item["taskId"] for item in r["items"]] for r in preview]
        require(isinstance(order, list) and len(order) == len(set(order)) == sum(map(len, groups)) <= 100
                and all([k for k in order if k in ids] == ids for ids in groups),
                "请先确认合并顺序，并保留每个原队列的先后顺序")
        return stamps, self.cutover_data(key, order, preview)

    @staticmethod
    def cutover_data(key, order, rows):
        return dict(physical=key, confirmed=True, order=order,
                    sources=[r for r in rows if "archive" not in r], archives=[r for r in rows if "archive" in r])

    def completed(self, key, token, order):
        plan = self.c.state.plans.get(key)
        if plan and plan.get("migrated"):
            require(plan.get("cutover") == dict(snapshot=token, order=order), CHANGED)
            return public_queue(plan, detail=True)

    async def migrate_all(self, plans, confirmed):
        """A single control decision. Replaying a lost reply cannot import twice."""
        from studio_consensus import MAX_COMMAND
        c = self.c
        async with self.cutover:
            require(c.clean() and c.state.streams and confirmed is True and isinstance(plans, list)
                    and plans and all(set(p) == {"physical", "snapshot", "order"} for p in plans), CHANGED)
            keys = [p["physical"] for p in plans]
            require(keys == sorted(set(keys)), CHANGED)
            done = {p["physical"]: self.completed(p["physical"], p["snapshot"], p["order"]) for p in plans}
            if all(done.values()):
                return dict(plans=done)
            require(keys == self.remaining(), CHANGED)
            # Complete every non-mutating check before fencing an old writer.
            prepared = [await self.prepare_cutover(p["physical"], p["snapshot"], p["order"]) for p in plans]
            preview = dict(plans=[v for _, v in prepared])
            require(len(sm.canonical(preview)) + 2048 < MAX_COMMAND, "队列内容过大，请按设备分别核对")
            await c.barrier()
            require(self.remaining() == keys, CHANGED)
            rows = []
            for stamps, plan in prepared:
                key = plan["physical"]
                rows.append(self.cutover_data(key, plan["order"], await self.sources(key, stamps)))
            return await c.submit("migrate", dict(plans=rows),
                                  op=sm.digest([c.log.group, "migrate-all", c.me, plans])[:32])

    async def migrate(self, key, token, order, confirmed):
        async with self.cutover:
            require(confirmed is True, CHANGED)
            if prior := self.completed(key, token, order):
                return prior
            stamps, _ = await self.prepare_cutover(key, token, order)
            await self.c.barrier()
            rows = await self.sources(key, stamps)
            return await self.c.submit("migrate", self.cutover_data(key, order, rows))


    async def ready_item(self, obj, plan, *, record=None, device=None, attachments=None):
        c = self.c
        source = None
        if record:
            from studio_catalog import HISTORY_BASE
            if record >= HISTORY_BASE:
                event = c.catalog.event(record)
                require(event and not event.get("review") and event["value"]["status"] != "review")
                v = event["value"]
                require(v["physical"] == c.catalog.physical(device)
                        and v["row"]["slice"]["sha256"] == obj.info["sha256"])
                source = [v["origin"], v["generation"], v["row"]["id"]]
            else:
                gen, _, _ = await asyncio.to_thread(c.history.studio_source, device)
                source = [c.me, gen, record]
        item = item_for(obj, plan, history=source, attachments=attachments)
        ref = await c.content.save(obj.buf.getvalue())
        require(item["file"] == ref, MISSING)
        await c.content.protect(ref)
        return item

    def intent(self, device, op, fields):
        """Look up a lost response before opening a consumed temporary upload.

        Only a digest of request fields is durable. Upload handles and
        one-shot preflight tokens never enter replicated command payloads.
        """
        if op is None:
            return None, None
        c, key = self.c, self.governed(device)
        require(key and self.plan(device) and sm.studio.NODE.fullmatch(op), CHECK)
        stamp = sm.digest([c.log.group, "queue", key, fields])
        if op not in c.state.operations:
            return stamp, None
        require(c.state.queue_ops.get(op) == (key, stamp), "请求编号已用于另一项操作")
        return stamp, dict(c.state.operations[op][1], device=device)

    async def edit(self, device, revision, *, action=None, entry=None, entries=None,
                   target=None, target_revision=None, obj=None, plan=None, record=None,
                   position=None, op=None, intent=None):
        c, key = self.c, self.governed(device)
        original = self.plan(device)
        if intent and op in c.state.operations:
            require(c.state.queue_ops.get(op) == (key, intent), "请求编号已用于另一项操作")
            return dict(c.state.operations[op][1], device=device)
        expected(original, revision)
        if not action:
            action = "added" if obj else "position" if position is not None else "removed"
        data = dict(physical=key, action=action, revision=revision)
        if intent:
            data["intent"] = intent
        old = None
        if entry is not None:
            old = exact_entry(original, entry)
            data.update(taskId=old["taskId"], entry=entry)
        if action == "position":
            data["position"] = position
        if action == "reordered":
            data["entries"] = entries
        if action == "moved":
            require(self.governed(target) and self.plan(target), "请先核对目标设备的工作室队列")
            data.update(target=self.key(target), targetRevision=target_revision)
        if obj:
            data["item"] = await self.ready_item(obj, plan, device=target or device, record=record,
                attachments=old["attachments"] if action == "moved" else None)
        result = await c.submit("queue", data, op=op)
        return dict(result, device=device, **(dict(targetDevice=target) if target else {}))

    def board(self, window=0, background=True):
        c, state = self.c, self.c.state
        require(c.ready(), CHECK)
        devices = []
        staged = c.catalog.queued_views()
        for key, desc in state.devices.items():
            plan = state.plans.get(key)
            local = next((p.info["id"] for p in c.printers if self.key(p.info["id"]) == key), None)
            q = public_queue(plan, detail=True) if plan else staged.get(key, dict(revision=0, items=[]))
            active = plan.get("active") if plan else None
            devices.append(dict(physical=key, device=local, name=desc["name"], kind=desc["kind"],
                                model=desc["model"], rotation=desc["rotate"],
                                migrated=bool(plan and plan["migrated"]),
                                pending=active["state"] if active else None,
                                unused=active["attempt"] if active and active["state"] == "claimed"
                                    and active["expires"] < time.time() else None, **q))
        history = [dict(id=k, name=t["task"], physical=t["physical"], status=t["status"],
                        changed=t["changed"], plate=t["plate"], sha256=t["file"]["sha"])
                   for k, t in state.tasks.items()]
        # An accepted command does not prove a finished print. Only a
        # matching run may update the display. Never resolve an unknown
        # send from this read-only projection or reuse it as a permit.
        results = {}
        for event in c.catalog.events():
            value = event["value"]
            if value.get("attempt"):
                results.setdefault(value["attempt"], []).append(event)
        for row in history:
            if row["status"] not in ("accepted", "started"):
                continue
            events = results.get(state.tasks[row["id"]].get("attempt"), [])
            if not events:
                continue
            event = events[0]
            value = event["value"]
            if len(events) != 1 or event.get("review") or value["physical"] != row["physical"]:
                row["status"] = "review"
            elif value["status"] in ("finished", "cancelled", "failed", "review"):
                row["status"] = value["status"]
                row["changed"] = max(row["changed"], value["row"]["seen"])
                row["record"] = c.catalog.event_number(event)
        history.extend(dict(id=uid, name="照片", physical=t["physical"], status=t["state"],
                            changed=t.get("finished", t["claimed"]), media=t["media"], job=t.get("job"))
                       for uid, t in state.attempts.items() if t["action"] == "photo")
        work = list(c.work.listing())
        background_count = sum(r["kind"] == "analysis" for _, r in work)
        if not background:
            work = [(k, r) for k, r in work if r["kind"] != "analysis"]
        work.sort(key=lambda p: (p[1]["status"] not in ("saved", "waiting", "running"),
                                 -p[1]["changed"], p[0]))
        history.sort(key=lambda row: (-row["changed"], row["id"]))
        if window:
            history = [h for h in history if h["status"] not in ("queued", "confirmed", "claimed", "uncertain")]
        return dict(revision=state.slot, devices=devices, scope=sm.digest([state.group, c.me]),
                    readinessKey=c.readiness_key(),
                    readOnly=not c.can_edit(), localWrites=bool(state.streams and c.clean()), changed=state.updated,
                    jobCount=len(history), workCount=len(work), backgroundCount=background_count,
                    jobs=history[:window or None],
                    compute=[dict(id=k, kind=r["kind"], status=r["status"], progress=r["progress"],
                                  input=r["input"]["sha"], version=r["version"], name=r.get("name", ""),
                                  attachments=len(r["attachments"]), parameters=r["parameters"],
                                  checkpoint=r.get("checkpoint"), changed=r["changed"])
                             for k, r in work[:window or None]])

    def diagnostics(self):
        c = self.c
        return dict(unresolved=sum(1 for p in c.state.plans.values() if p["active"]),
                    cutover=sum(int(p["migrated"]) for p in c.state.plans.values()))

    async def tick(self):
        self.guard_lights()
        await self.reconcile()

    def install(self, admin):
        @admin.get("/manage/studio/tasks")
        async def board(request: Request, window: int = 0, background: bool = True):
            self.c.local(request)
            if not self.c.ready():
                return dict(devices=[], jobs=[], compute=[], enabled=False)
            if window < 0:
                raise HTTPException(400)
            return dict(self.board(window, background), enabled=True)

        @admin.post("/manage/studio/tasks")
        async def edit(request: Request):
            c = self.c
            c.local(request)
            data = await mesh.settings_body(request, limit=32768)
            try:
                require(c.ready(), CHECK)
                action = data["action"]
                if action == "preview-all":
                    require(set(data) == {"action"})
                    return await self.review_all()
                if action == "migrate-all":
                    require(set(data) == {"action", "plans", "confirmed"})
                    return await self.migrate_all(data["plans"], data["confirmed"])
                key = data["physical"]
                require(key in c.state.devices)
                if action == "withdraw":
                    require(set(data) == {"action", "physical", "revision", "attempt"})
                    return await c.submit("withdraw", {k: v for k, v in data.items() if k != "action"})
                if action == "preview":
                    return await self.preview(key)
                if action == "migrate":
                    return await self.migrate(key, data["snapshot"], data["order"], data["confirmed"])
                require(action in ("removed", "reordered", "position"))
                op = data["op"]
                require(sm.studio.NODE.fullmatch(op))
                return await c.submit("queue", {k: v for k, v in data.items() if k != "op"}, op=op)
            except Conflict as exc:
                raise HTTPException(409, str(exc)) from None
            except INVALID:
                raise HTTPException(409, CHANGED) from None

        @admin.get("/manage/studio/operations/{op}")
        async def receipt(op: str, physical: str, request: Request):
            c = self.c
            c.local(request)
            if not c.ready() or c.state.queue_ops.get(op, (None,))[0] != physical:
                raise HTTPException(404)
            return c.state.operations[op][1]

        @admin.get("/manage/studio/tasks/{task_id}")
        @admin.get("/manage/studio/tasks/{task_id}/{part}")
        async def asset(task_id: str, request: Request, part: str = "info"):
            from shared_files import preview_bytes, response
            self.c.local(request)
            try:
                c = self.c
                require(c.ready() and SHA.fullmatch(task_id)
                        and part in {"info", "paths", "top", "cover", "download"})
                channel = c.channel
                def current():
                    return c.state.tasks.get(task_id) or c.catalog.queued_asset(task_id)
                item = current()
                require(item, MISSING)
                content = await c.content.read(item["file"]["sha"])
                require(len(content) == item["file"]["size"])
                data = (content if part == "download" else await asyncio.to_thread(
                    preview_bytes, content, item["plate"], part, c.history))
                require(c.ready() and c.channel is channel and current() == item
                        and item["file"]["sha"] in c.content.entries())
                return data if part == "info" else response(part, data, item["filename"])
            except INVALID:
                raise HTTPException(404, MISSING) from None


    def prepare(self, device, entry):
        c, key = self.c, self.c.devices.verify(device)
        plan = self.plan(device.info["id"])
        require(plan and not plan["active"], HOLD)
        attempt = secrets.token_hex(16)
        if entry is not None:
            uid = exact_entry(plan, entry)["taskId"]
            require(uid == plan["items"][0]["taskId"])
        else:
            uid = sm.digest([c.log.group, c.me, attempt])
        return dict(physical=key, profile=c.state.devices[key]["profile"], revision=plan["revision"],
                    epoch=c.state.epoch, membership=c.log.version, taskId=uid, attempt=attempt)

    def dispatch(self, ticket):
        require(ticket.studio and ticket.check, CHECK)
        return Dispatch(self, ticket)

    async def receipt(self, key, row, status, observed):
        data = dict(physical=key, attempt=row["attempt"], sequence=row["sequence"], name=row["name"],
                    verified=True, command=row["command"], observed=int(observed), result=status)
        return await self.c.submit("receipt", data)

    async def reconcile(self):
        # Only observe. Never call a send function, even on a clean restart.
        c = self.c
        for key, plan in list(c.state.plans.items()):
            row = plan["active"]
            if not row or row["state"] != "uncertain":
                continue
            p = next((p for p in c.printers if self.key(p.info["id"]) == key), None)
            if not p:
                continue
            try:
                c.devices.verify(p)
                with p.lock:
                    if p.state_updated <= row["consumed"]:
                        continue
                    if row["action"] == "start":
                        if (getattr(p, "studio_observed", {}).get("start", p.state_updated) < row["consumed"]
                                or p.data.get("subtask_name") != row["name"] or p.data.get("gcode_state") not in ACTIVE
                                or not reprint.re.search(r"-R[0-9a-f]{12}-" + row["sha"][:8] + "$", row["name"])):
                            continue
                        status = "started"
                    else:
                        if row["owner"] != c.me or not self.matches(p, row):
                            continue
                        status = "accepted"
                    observed = p.state_updated
                await self.receipt(key, row, status, observed)
            except INVALID:
                continue

    @staticmethod
    def matches(p, row):
        target = row["target"]
        field_at = getattr(p, "studio_observed", {}).get(row["action"], 0)
        if (field_at <= row["checked"] or field_at < row["consumed"]
                or not fresh_sample(field_at, p._field_ticks.get(row["action"]), 45)):
            return False
        if row["action"] == "speed":
            return (p.data.get("spd_lvl") in (target, str(target)) and p.job.token
                    and sm.digest(p.job.token) == row.get("job"))
        if row["action"] == "sound":
            return prompt_sound(p.data) is target
        return row["action"] == "light" and p._light_mode() == ("on" if target else "off")

    @staticmethod
    def check_control(p, action, args):
        with p.lock:
            now = time.time()
            fresh = getattr(p, "studio_observed", {}).get(action, 0)
            require(fresh_sample(fresh, p._field_ticks.get(action), 45, now=now)
                    and time.monotonic() >= p.switch_next.get(action, 0), CHECK)
            if action == "speed":
                require(p.can_speed_locked(*args), CHECK)
            elif action == "light":
                require(p._light_mode() == ("off" if args[0] else "on"), CHECK)
            else:
                require(action == "sound" and prompt_sound(p.data) is (not args[0]), CHECK)
            return now

    async def photo(self, doc):
        c, p = self.c, doc.printer
        key = self.execution(p.info["id"])
        plan = self.plan(p.info["id"])
        require(key and plan and not plan["active"], HOLD)
        require(key not in c.devices.dynamic and key in c.devices.configured(),
                "此连接仅可查看照片打印机，请选择已核验的本地连接")
        profile = c.devices.profile(key)
        require(profile and profile["template"]["driver"] == "ipp"
                and profile["row"]["ipp_uuid"] == p.ipp_uuid, CHECK)
        # IPP provides no authenticated shared credential. The UUID proves
        # continuity for an operator-configured path only, never authority
        # for an automatically discovered sender.
        await asyncio.to_thread(photo_print.preflight, p, doc.media, doc.identity)
        sha = hashlib.sha256(doc.data).hexdigest()
        ident = secrets.token_hex(16)
        ticket = dict(physical=key, profile=c.state.devices[key]["profile"], revision=plan["revision"],
                      attempt=ident, taskId=None, entry=None, sha=sha, action="photo", media=doc.media,
                      observed=int(time.time()), confirmed=True, expires=int(time.time())+80,
                      inspection=sm.digest([key, ident, sha, list(map(str, doc.identity)), doc.media]))
        dispatch = Dispatch(self, None, ticket=ticket)
        try:
            await dispatch.claim(ticket)
            await asyncio.to_thread(photo_print.preflight, p, doc.media, doc.identity)
            await dispatch.check("check")
            require(p in c.printers and (p.host, p.ipp_uuid, p.info["name"]) == doc.identity, CHECK)
            await dispatch.consume(dict(sequence_id=ident, subtask_name="photo", media=doc.media, sha=sha))
            await dispatch.check("check")
            require(p in c.printers and (p.host, p.ipp_uuid, p.info["name"]) == doc.identity
                    and c.devices.profile(key) == profile and hashlib.sha256(doc.data).hexdigest() == sha, CHECK)
            dispatch.sent = True
            result = await asyncio.to_thread(photo_print.submit, doc)
            if result.get("status") == "accepted":
                active = dispatch.active()
                require(active and active["state"] == "uncertain", HOLD)
                await c.submit("receipt", dict(physical=key, attempt=ident, sequence=ident, name="photo",
                    verified=True, command=active["command"], observed=int(time.time()),
                    result="accepted", job=result["job"]))
            return result
        except INVALID:
            if dispatch.consumed:
                return dict(status="uncertain")
            raise
        finally:
            await dispatch.close()

    async def control(self, printer, action, args, send):
        c = self.c
        key = c.devices.verify(printer)
        plan = self.plan(printer.info["id"])
        require(plan and not plan["active"], HOLD)
        checked = self.check_control(printer, action, args)
        ticket = dict(physical=key, profile=c.state.devices[key]["profile"], revision=plan["revision"],
                      attempt=secrets.token_hex(16), taskId=None, entry=None,
                      action=action, target=args[0], job=sm.digest(args[1]) if action == "speed" else None,
                      checked=checked, previous=args[2] if action == "speed" else None,
                      observed=int(printer.state_updated), confirmed=True, expires=int(time.time())+20,
                      inspection=sm.digest([key, action, args, printer.state_updated]))
        dispatch = Dispatch(self, None, ticket=ticket)
        try:
            await dispatch.claim(ticket)
            c.devices.verify(printer)
            self.check_control(printer, action, args)
            sequence = str(secrets.randbelow(900000000) + 100000000)
            await dispatch.consume(dict(sequence_id=sequence, subtask_name=action, args=args))
            await dispatch.check("check")
            c.devices.verify(printer)
            self.check_control(printer, action, args)
            # Use exactly the sequence committed to the log.
            dispatch.sent = True
            return send(printer, *args, sequence=sequence)
        finally:
            await dispatch.close()


class Dispatch:
    """A single ephemeral capability tied to the exact durable attempt.

    Another process can finish replication of our decision but cannot acquire
    this object. A lost response after consume is always an uncertain send.
    """
    def __init__(self, tasks, launch, *, ticket=None):
        self.tasks, self.c = tasks, tasks.c
        self.ticket = ticket or launch.studio
        self.launch = launch
        self.channel = self.c.channel
        self.epoch = self.c.state.epoch
        self.key = self.ticket["physical"]
        self.ident = self.ticket["attempt"]
        self.sent = False
        self.consumed = False
        self.attempted = False
        self.inspection = None
        self.started, self.created = time.monotonic(), time.time()

    def active(self):
        if self.c.channel is self.channel and self.c.ready():
            row = self.c.state.plans[self.key]["active"]
            if row and row["attempt"] == self.ident and row["owner"] == self.c.me:
                return row

    def ensure_peers(self):
        row = self.active()
        # The signed expiration is shared. This one-shot sender also measures
        # the actual elapsed interval across protection, voting and publication.
        elapsed = time.monotonic() - self.started
        if not (row and self.c.clean() and row["epoch"] == self.epoch == self.c.state.epoch
                and row["membership"] == self.c.log.version and row["inspection"] == self.inspection
                and row["state"] == ("uncertain" if self.consumed else "claimed")
                and row["profile"] == self.c.state.devices[self.key]["profile"]
                and self.created <= time.time() <= row["expires"]
                and 0 <= elapsed <= row["expires"] - self.created and not self.sent):
            raise HTTPException(409, CHECK)
        if self.launch:
            self.c.devices.verify(self.launch.printer)

    async def claim(self, body):
        self.inspection = body["inspection"]
        self.attempted = True
        await self.c.submit("claim", body)
        self.ensure_peers()

    async def reserve(self, obj, plan, slots):
        c, t = self.c, self.launch
        require(self.ticket["epoch"] == c.state.epoch and self.ticket["membership"] == c.log.version
                and t.check and t.check.valid(t.check.key), CHECK)
        c.devices.verify(t.printer)
        row = dict(self.ticket, action="start", entry=t.entry, sha=t.digest, plate=t.plate,
                   slots=slots, rolls=t.stamp[5].hex(), confirmed=True,
                   observed=int(t.printer.state_updated),
                   expires=int(time.time() + min(t.expires, t.check.expires) - time.monotonic()),
                   bed=sm.digest([t.check.key, t.check.captured]))
        if t.entry is None:
            row["item"] = await self.tasks.ready_item(obj, plan, record=t.record, device=t.printer.info["id"])
        else:
            item = exact_entry(c.state.plans[self.key], t.entry)
            require(item["limits"] == json.loads(sm.canonical(plan)) and item["file"]["sha"] == t.digest)
            await c.content.protect(item["file"])
        row["inspection"] = sm.digest([row, plan, self.ident])
        await self.claim(row)

    async def check(self, action):
        require(action == "check")
        self.ensure_peers()
        await self.c.barrier()
        self.ensure_peers()

    async def consume(self, command):
        self.ensure_peers()
        require(not self.consumed)
        data = dict(physical=self.key, attempt=self.ident, revision=self.ticket["revision"],
                    inspection=self.inspection, command=sm.digest(command),
                    sequence=command["sequence_id"], name=command["subtask_name"])
        await self.c.submit("consume", data)
        self.consumed = True
        self.ensure_peers()

    async def resolve(self, status, receipt):
        row = self.active()
        if not (row and row["state"] == "uncertain" and receipt["sequence"] == row["sequence"]
                and status in ("started", "accepted", "rejected")):
            return
        printer = self.launch.printer
        self.c.devices.verify(printer)
        with printer.lock:
            if status == "started":
                require(printer.data.get("subtask_name") == row["name"]
                        and printer.data.get("gcode_state") in ACTIVE and printer.state_updated >= row["consumed"])
                observed = printer.state_updated
            else:
                require(receipt.get("status") == status and printer.dispatch is receipt)
                observed = time.time()
        return await self.tasks.receipt(self.key, row, status, observed)

    async def close(self):
        if self.attempted and not self.consumed:
            with contextlib.suppress(*INVALID):
                row = self.active()
                if row and row["state"] == "claimed":
                    await self.c.submit("release", dict(physical=self.key, attempt=self.ident))
