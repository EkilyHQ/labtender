"""Checksummed, resumable studio objects. No authority is inferred from a filename."""
import asyncio
import hashlib
import sqlite3
import time
import weakref

from cryptography.exceptions import InvalidTag

from fastapi import HTTPException, Request

import mesh
import studio_members as sm
import studio_migration
from studio_plans import Conflict, blob, majority, require
from studio_store import BLOCK, Store, decode, encode

MISSING = "暂时无法读取完整原件，请稍后再试"
UNPROTECTED = "尚未保存第二份可用副本。请稍后核对，任务未提交。"


def refs(item):
    if item.get("file"):
        yield item["file"]
    for key in ("input", "result"):
        if item.get(key):
            yield item[key]
    yield from item.get("attachments", ())
    yield from item.get("files", ())


def cold_check(home, key, log, position, entries, index_digest):
    """No network, scheduler or printer handles. Reconstruct the index first."""
    from studio_consensus import Journal
    from studio_devices import valid_profile
    from hmac import compare_digest
    restored = set()
    errors = sm.INVALID + (InvalidTag, OSError, sqlite3.Error, LookupError)
    vault = Store(home, key, log.group, readonly=True)
    try:
        journal = Journal(vault, sm.signer(key), log)
        require(journal.position() == position and journal.state.authorized(journal.me))
        require(journal.events.digest() == index_digest)
        restored.add(index_digest)
        for physical, desc in journal.state.devices.items():
            if desc["rotate"]:
                continue
            try:
                valid_profile(vault.get("profile", physical), desc)
                restored.add(desc["profile"])
            except errors:
                continue
        for sha, ref in entries.items():
            try:
                size = vault.get("verified", sha)
                require(size == ref["size"])
                digest = hashlib.sha256()
                for block in vault.blocks(sha, size):
                    digest.update(block)
                if compare_digest(digest.hexdigest(), sha):
                    restored.add(sha)
            except errors:
                continue
        return restored
    finally:
        vault.close()


class Content:
    methods = {"have", "stage", "piece", "finish", "read", "inventory"}

    def __init__(self, center):
        self.c = center
        self.proof, self.peers = {}, {}
        self.audit = None
        self.checked = set()
        self.not_before = 0
        self.cursor = 0
        self.retries = {}
        self.fetching = weakref.WeakValueDictionary()
        self.verifying = asyncio.Lock()

    def stop(self):
        self.proof.clear()
        self.peers.clear()
        self.checked.clear()
        self.retries.clear()
        self.audit = None
        self.not_before = 0

    def visible(self, row, *, retained=False):
        c = self.c
        if row.get("type") == "directory" and isinstance(row.get("value"), dict):
            value = row["value"]
            if ("queue" in value and isinstance(value.get("physical"), str)
                    and c.state.plans.get(value["physical"], {}).get("migrated")):
                return False
        if row.get("kind") in ("train", "analysis"):
            from studio_workloads import inputs_current
            return (inputs_current(c.state, row, retained=retained) and
                    all(self.visible(c.state.records[uid]) for uid in row.get("samples", {})))
        if row.get("type") == "sample":
            from studio_data import expired
            if expired(row["value"]):
                return False
        return (not row.get("deleted") and (row.get("scope") != "borrowed" or
                row["source"] == c.me or c.peer(row["source"]) and c.state.authorized(row["source"])))

    def entries(self):
        s = self.c.state
        index = {}
        for item in (*s.tasks.values(), *s.compute.values(), *s.records.values()):
            # Keep a recoverable analysis in the encrypted recycle unit
            # while hiding it from work and report APIs until restoration.
            if self.visible(item, retained=True):
                for ref in refs(item):
                    if ref["sha"] in s.directory.retired and ("taskId" in item or item.get("type") == "directory"):
                        continue
                    index[ref["sha"]] = ref
        return index

    def reconnected(self):
        self.retries.clear()
        self.not_before = 0

    def changed(self):
        self.peers.clear()
        self.reconnected()
        self.audit = None
        if self.c.ready():
            self.purge()

    def purge(self):
        """An independently owned object of the same hash always survives."""
        c = self.c
        live = self.entries()
        hidden = {r["sha"] for row in (*c.state.records.values(), *c.state.compute.values())
                  if not self.visible(row, retained=True) for r in refs(row)}
        hidden.update(c.state.directory.retired)
        for sha in hidden - live.keys():
            c.vault.discard(sha)
            self.checked.discard(sha)
            self.proof.pop(sha, None)

    def committed(self, cmd):
        self.not_before = 0
        if cmd["kind"] in ("catalog", "pin", "annotate", "revoke", "retire", "organize", "migrate"):
            self.purge()
        if cmd["kind"] in ("council", "admit", "revoke", "retire", "domains"):
            self.peers.clear()
            self.reconnected()
        if cmd["kind"] in ("revoke", "retire"):
            self.audit = None

    async def check(self, ref):
        c, vault = self.c, self.c.vault
        sha, size = ref["sha"], ref["size"]
        digest = hashlib.sha256()
        try:
            for n, block in enumerate(vault.blocks(sha, size)):
                digest.update(block)
                if n % 8 == 7:
                    await asyncio.sleep(0)
                    require(c.vault is vault)
            require(digest.hexdigest() == sha, MISSING)
        except (ValueError, TypeError, InvalidTag):
            if c.vault is vault:
                vault.discard(sha)
            self.checked.discard(sha)
            raise Conflict(MISSING) from None
        vault.put("verified", sha, size)
        self.checked.add(sha)

    async def save(self, raw):
        require(self.c.clean() and raw)
        vault = self.c.vault
        sha = hashlib.sha256(raw).hexdigest()
        ref = dict(sha=sha, size=len(raw))
        if not vault.has(sha):
            for offset in range(0, len(raw), BLOCK):
                vault.stage(sha, offset // BLOCK, raw[offset:offset + BLOCK])
                if (offset // BLOCK) % 8 == 7:
                    await asyncio.sleep(0)
                    require(self.c.vault is vault)
        if sha not in self.checked:
            await self.check(ref)
        return ref

    async def receive(self, who, method, body):
        c = self.c
        require(body["epoch"] == c.state.epoch)
        if method == "inventory":
            require(isinstance(body["files"], list) and len(body["files"]) <= 250)
            allowed = self.entries()
            return dict(checked=[k for k in body["files"] if k in allowed and k in self.checked],
                        profiles=[d["profile"] for k, d in c.state.devices.items() if c.devices.profile(k)],
                        position=c.journal.position(), index=c.journal.events.digest())
        ref = blob(body["ref"])
        sha, size = ref["sha"], ref["size"]
        if method == "read":
            require(self.entries().get(sha) == ref and c.vault.has(sha))
            index = body["index"]
            require(type(index) is int and 0 <= index < (size + BLOCK - 1) // BLOCK)
            return dict(block=encode(c.vault.piece(sha, index)))
        if c.vault.has(sha):
            if sha not in self.checked:
                await self.check(ref)
            return dict(held=True)
        if method == "have":
            return dict(held=False)
        if method == "stage":
            # One unfinished upload per sender and digest. Never expose
            # uncommitted content through the catalog or a member download.
            require(size <= 2 * 1024**3)
            c.vault.put("incoming", sha, dict(owner=who, ref=ref, epoch=c.state.epoch, time=time.time()))
            return dict(parts=c.vault.parts(sha))
        pending = c.vault.get("incoming", sha)
        require(pending and pending["owner"] == who and pending["ref"] == ref
                and pending["epoch"] == c.state.epoch and 0 <= time.time() - pending["time"] < 3600)
        if method == "piece":
            index, block = body["index"], decode(body["block"])
            require(len(block) == min(BLOCK, size - index * BLOCK))
            c.vault.stage(sha, index, block)
            return dict(ok=True)
        require(method == "finish")
        await self.check(ref)
        c.vault.drop("incoming", sha)
        return dict(held=True)

    async def send(self, peer, ref):
        c, channel = self.c, self.c.channel
        stamp = dict(epoch=c.state.epoch, ref=ref)
        result = await c.call(peer, "stage", stamp)
        if not result or result.get("held"):
            return bool(result and result.get("held"))
        parts = set(result["parts"])
        for i in range((ref["size"] + BLOCK - 1) // BLOCK):
            if i in parts:
                continue
            require(c.channel is channel and c.state.epoch == stamp["epoch"])
            raw = c.vault.piece(ref["sha"], i)
            sent = await c.call(peer, "piece", dict(stamp, index=i, block=encode(raw)), timeout=30)
            if not sent:
                return False
        done = await c.call(peer, "finish", stamp, timeout=60)
        return bool(done and done.get("held") and c.channel is channel)

    async def protect(self, ref):
        c, channel, state = self.c, self.c.channel, self.c.state
        require(c.clean() and c.vault.has(ref["sha"]), MISSING)
        peers = state.active(c.log) - {c.me}
        owners = {c.me}
        if not peers:
            return owners
        # A majority plus a second installation even before a new voter
        # set is commissioned. Non-voters can originate and receive data.
        async def copy(peer):
            return peer if await self.send(peer, ref) else None
        jobs = [asyncio.create_task(copy(k)) for k in peers]
        try:
            for future in asyncio.as_completed(jobs):
                if who := await future:
                    owners.add(who)
                if len(owners) >= 2 and majority(state.voters, owners):
                    break
        finally:
            for task in jobs:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        require(c.channel is channel and c.state.epoch == state.epoch and len(owners) >= 2
                and majority(state.voters, owners), UNPROTECTED)
        self.proof[ref["sha"]] = owners
        return owners

    async def fetch(self, ref):
        # A pull from a foreground reader can overlap the repair sweep.
        # Never interleave different partial transfers for the same digest.
        channel = self.c.channel
        async with self.fetching.setdefault(ref["sha"], asyncio.Lock()):
            require(self.c.channel is channel, MISSING)
            await self._fetch(ref)
            self.retries.pop(ref["sha"], None)

    async def _fetch(self, ref):
        c, channel = self.c, self.c.channel
        sha = ref["sha"]
        require(c.ready() and self.entries().get(sha) == ref, MISSING)
        if c.vault.has(sha):
            if sha not in self.checked:
                await self.check(ref)
            return
        if await studio_migration.repair(c, ref):
            return
        require(c.channel is channel and c.ready() and self.entries().get(sha) == ref, MISSING)
        parts = set(c.vault.parts(sha))
        peers = c.state.active(c.log) - {c.me}
        def cost(k):
            pk = c.peer(k)
            return (sha not in self.peers.get(k, {}).get("checked", ()), not pk or not c.room.connected(pk),
                    (c.room.quality.get(pk) or {}).get("delay", 999))
        candidates = sorted((k for k in peers if (pk := c.peer(k)) and c.room.replica_target(pk)), key=cost)
        epoch = c.state.epoch
        for i in range((ref["size"] + BLOCK - 1) // BLOCK):
            if i in parts:
                continue
            winner, block = await self.read_block(candidates, ref, i, epoch, channel)
            require(c.channel is channel and c.state.epoch == epoch and self.entries().get(sha) == ref
                    and winner in c.state.active(c.log), MISSING)
            c.vault.stage(sha, i, block)
            if candidates[0] != winner:
                candidates.remove(winner)
                candidates.insert(0, winner)
        await self.check(ref)

    async def read_block(self, candidates, ref, index, epoch, channel):
        """Allow one other authorized copy to answer a slow read.

        Only the selected block is staged. Subsequent blocks start with the
        responding member. The full digest is verified before any use.
        """
        c = self.c
        waiting = {}
        remaining = iter(candidates)
        length = min(BLOCK, ref["size"] - index * BLOCK)
        async def read(who):
            return await c.call(who, "read", dict(ref=ref, index=index, epoch=epoch), timeout=30)
        try:
            exhausted = False
            while waiting or not exhausted:
                require(c.channel is channel and c.state.epoch == epoch and c.ready(), MISSING)
                if len(waiting) < 2 and not exhausted:
                    peer = next(remaining, None)
                    if peer is None:
                        exhausted = True
                    else:
                        waiting[asyncio.create_task(read(peer))] = peer
                if not waiting:
                    break
                done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED,
                                             timeout=1.2 if len(waiting) == 1 and not exhausted else None)
                for task in done:
                    who = waiting.pop(task)
                    try:
                        got = task.result()
                        if isinstance(got, dict) and isinstance(got.get("block"), str):
                            block = decode(got["block"])
                            if len(block) == length:
                                return who, block
                    except (ValueError, TypeError, OSError, HTTPException):
                        continue
            raise Conflict(MISSING)
        finally:
            for job in waiting:
                job.cancel()
            if waiting:
                await asyncio.gather(*waiting, return_exceptions=True)

    async def read(self, sha):
        c, channel = self.c, self.c.channel
        ref = self.entries().get(sha)
        require(ref, MISSING)
        for attempt in range(2):
            await self.fetch(ref)
            require(c.channel is channel and c.ready() and self.entries().get(sha) == ref, MISSING)
            try:
                raw = await asyncio.to_thread(c.vault.read, sha)
            except (ValueError, InvalidTag, sqlite3.Error):
                require(c.channel is channel and c.ready() and self.entries().get(sha) == ref, MISSING)
                c.vault.discard(sha)
                self.checked.discard(sha)
                self.not_before = 0
                continue
            require(c.channel is channel and c.ready() and self.entries().get(sha) == ref, MISSING)
            return raw
        raise Conflict(MISSING)

    async def audit_peers(self, entries):
        c, state, channel = self.c, self.c.state, self.c.channel
        keys = list(entries)
        async def remote(k):
            checked = set()
            index = None
            for start in range(0, max(1, len(keys)), 250):
                response = await c.call(k, "inventory", dict(epoch=state.epoch, files=keys[start:start+250]))
                if not response or c.channel is not channel or response["position"] != [state.slot, state.head]:
                    return
                digest = response.get("index", state.head if not state.streams else None)
                if start and index != digest:
                    return
                index = digest
                checked.update(response["checked"])
            return k, dict(checked=checked, profiles=response["profiles"],
                           at=time.monotonic(), position=response["position"], index=index)
        surveys = await asyncio.gather(*(remote(k) for k in state.active(c.log) - {c.me}))
        if c.state is state:
            self.peers = dict(x for x in surveys if x)

    async def tick(self):
        c, channel = self.c, self.c.channel
        if time.monotonic() < self.not_before:
            return
        self.not_before = time.monotonic() + 25
        self.purge()
        entries = self.entries()
        # Restoring local bytes must not wait for unrelated inventories.
        # Each gap gets its own bounded backoff. A new member therefore
        # retries a transient miss on the next tick, not after a full sweep.
        missing = entries.keys() - self.checked
        self.retries = {k: v for k, v in self.retries.items() if k in missing}
        now = time.monotonic()
        todo = [v for k, v in entries.items() if k in missing and self.retries.get(k, (0, 0))[0] <= now]
        limit = asyncio.Semaphore(2)

        async def repair(ref):
            async with limit:
                if c.channel is not channel:
                    return
                try:
                    await self.fetch(ref)
                except (Conflict, OSError, InvalidTag):
                    if c.channel is channel:
                        sha = ref["sha"]
                        delay = min(60, max(2, self.retries.get(sha, (0, 0))[1] * 2))
                        self.retries[sha] = time.monotonic() + delay, delay

        start = self.cursor % max(1, len(todo))
        # Verify already present bytes first on cold boot. The download
        # budget goes first to queue files, then to the rotating backlog.
        queued = {r["sha"] for t in c.state.tasks.values() if t["status"] in ("queued", "uncertain")
                  for r in refs(t)}
        queued.update(r["sha"] for row in c.state.records.values()
                      if row["type"] == "directory" and "queue" in row["value"] and self.visible(row)
                      for r in row["files"])
        local = c.vault.local_candidates() if len(todo) > 12 else set()
        batch = sorted(todo[start:] + todo[:start],
                       key=lambda r: (r["sha"] not in local, r["sha"] not in queued))[:12]
        await asyncio.gather(self.audit_peers(entries), *(repair(r) for r in batch))
        if c.channel is not channel:
            return
        self.cursor += len(batch)
        if len(todo) > len(batch):
            self.not_before = 0
            c.wake.set()
        elif self.retries:
            self.not_before = min(self.not_before, min(when for when, _ in self.retries.values()))
        for sha, rec in list(c.vault.items("incoming")):
            if rec["epoch"] != c.state.epoch or rec["time"] < time.time() - 3600:
                c.vault.drop("incoming", sha)
                if not c.vault.has(sha) and sha not in entries:
                    c.vault.discard(sha)
        if (self.entries().keys() <= self.checked and all(c.devices.profile(k)
                                                       for k in c.state.devices)):
            c.vault.put("system", "complete", [c.state.slot, c.journal.events.digest()])

    async def verify_recovery(self):
        require(not self.verifying.locked(), "本机正在核验副本")
        async with self.verifying:
            c, log = self.c, self.c.log
            channel, state, position = c.channel, c.state, c.journal.position()
            digest = c.journal.events.digest()
            entries = self.entries()
            restored = await asyncio.to_thread(cold_check, c.home, c.room.key, log, position, entries, digest)
            require(c.channel is channel and c.clean() and c.state.epoch == state.epoch)
            self.audit = dict(at=int(time.time()), revision=position[0], restored=restored)
            current = self.entries()
            for sha, ref in entries.items():
                if current.get(sha) != ref:
                    continue
                if sha in restored:
                    self.checked.add(sha)
                elif c.vault.has(sha):
                    self.checked.discard(sha)
                    try:
                        await self.check(ref)
                    except Conflict:
                        self.not_before = 0
                        c.wake.set()
                    require(c.channel is channel and c.clean() and c.state.epoch == state.epoch)
                    current = self.entries()
            return self.diagnostics()["replicas"]

    def manifest(self):
        c, state = self.c, self.c.state
        audit = self.audit or {}
        completed = audit.get("restored", set())
        position = c.journal.position()
        digest = c.journal.events.digest()
        current = {k: r for k, r in self.peers.items() if time.monotonic()-r["at"] <= 90
                   and k in state.active(c.log)}
        rows = []

        def add(kind, key, label, held, ok, peers):
            owners = set(peers)
            if ok:
                owners.add(c.me)
            # Distinct nodes in the same cabinet can share a power supply.
            # Unknown locations must never inflate independent-copy counts.
            domains = {state.domains[k].casefold() for k in owners if state.domains.get(k)}
            rows.append(dict(type=kind, digest=key, label=label, complete=held, available=ok,
                             recovered=ok and key in completed, copies=len(owners),
                             domains=len(domains), protected=len(domains) >= 2))
        add("index", digest, "工作室索引和执行记录", True, True,
            [k for k, r in current.items() if r["position"] == position and r["index"] == digest])
        for key, desc in state.devices.items():
            ok = c.devices.profile(key) is not None
            add("device", desc["profile"], desc["name"], ok, ok,
                [k for k, r in current.items() if desc["profile"] in r["profiles"]])
        for sha in self.entries():
            add("file", sha, c.catalog.asset(sha) or sha[:12], c.vault.has(sha), sha in self.checked,
                [k for k, r in current.items() if sha in r["checked"]])
        return rows

    def diagnostics(self):
        rows = self.manifest()
        missing = [r for r in rows if not r["available"]]
        complete = self.c.vault.get("system", "complete", [0, None])
        return dict(replicas=dict(listed=len(rows), checked=len(rows)-len(missing),
                    complete=complete[0] if complete[1] == rows[0]["digest"] and not missing else 0,
                    present=sum(r["complete"] for r in rows), recovered=sum(r["recovered"] for r in rows),
                    verifiedAt=(self.audit or {}).get("at"), verifiedRevision=(self.audit or {}).get("revision"),
                    protected=sum(r["protected"] for r in rows), missing=[r["digest"] for r in missing]))

    def install(self, admin):
        @admin.get("/manage/studio/migration")
        async def migration(request: Request):
            self.c.local(request)
            if not self.c.ready():
                raise HTTPException(404)
            return await studio_migration.inventory(self.c)

        @admin.post("/manage/studio/audit")
        async def verify(request: Request):
            self.c.local(request)
            try:
                require(self.c.clean() and await mesh.settings_body(request, limit=128) == {"verify": True})
                return await self.verify_recovery()
            except sm.INVALID + (InvalidTag, OSError, sqlite3.Error, LookupError):
                raise HTTPException(409, "当前无法独立验证副本，请核对缺口及权限后重试") from None

        @admin.get("/manage/studio/replicas")
        async def manifest(request: Request):
            self.c.local(request)
            if not self.c.ready():
                raise HTTPException(404)
            return self.manifest()
