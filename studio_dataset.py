"""Manager-only views over one local dataset and the directly paired sources."""
import asyncio
import io
import json
import sqlite3
import tempfile
import zipfile

from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from PIL import Image
from starlette.background import BackgroundTask

import bed_check
import mesh
import studio_data
import view_cache
from replica_data import MAX_DOCUMENT, encode, sha
from replication import identity
from studio_plans import Conflict, majority

BROKEN = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RecursionError, Image.DecompressionBombError)
MAX_BATCH = 100


def thumbnail(raw):
    with Image.open(io.BytesIO(raw), formats=("JPEG",)) as photo:
        photo.thumbnail((400, 300))
        out = io.BytesIO()
        photo.convert("RGB").save(out, format="JPEG", quality=78)
        return out.getvalue()


def digest(data):
    return sha(encode(dict(items=[r for r in data["items"] if r["shared"]], purged=data["purged"])))


def checked_id(key):
    if not isinstance(key, str) or not bed_check.ITEM_ID.fullmatch(key):
        raise HTTPException(400, "照片编号无效")
    return key


def require(test):
    if not test:
        raise HTTPException(400, "数据集请求格式有误")


def status(report, marker):
    if report.get("damaged"):
        return "damaged"
    if report.get("recoverable") and report.get("datasetDigest") == marker:
        return "verified"
    phase = report.get("phase")
    return phase if phase in ("offline", "space", "error", "syncing", "unsupported") else "pending"


class Dataset:
    def __init__(self, room, photos):
        self.room, self.photos = room, photos
        self.reads = asyncio.Semaphore(4)
        self.exports = asyncio.Semaphore(1)
        photos.dataset = self

    @property
    def node(self):
        return self.room.identity["nodeId"]

    def scope(self, node):
        """Live authorization for the native dataset and incoming callers."""
        c = getattr(self.room, "center", None)
        if c and c.ready():
            for key, card in c.log.cards.items():
                if card["node"] != node or key not in c.state.joined:
                    continue
                if key in c.state.banned or (key != c.me and not c.peer(key)):
                    continue
                return c, key
        return None, None

    def archive(self, node):
        """Resolve a historical author, never a caller or a transport peer."""
        c = getattr(self.room, "center", None)
        if c and c.ready():
            keys = [k for k in c.state.joined if c.log.cards[k]["node"] == node]
            if len(keys) == 1:
                return c, keys[0]
        return None, None

    def blocked(self, node):
        c = getattr(self.room, "center", None)
        return (c and c.ready() and any(c.log.cards[k]["node"] == node for k in c.state.banned)
                and not self.scope(node)[0])

    async def project(self):
        c, who = self.scope(self.node)
        if c:
            await asyncio.to_thread(self.photos.project, c.catalog.samples(who))

    async def overlay(self, result):
        node = result["node"]
        revoked = result.pop("_purged", {})
        c, who = self.archive(node)
        if self.blocked(node):
            result.update(items=[], writable=False, online=False)
        if not c:
            return result
        if self.room.replication and node != self.node:
            revoked = await asyncio.to_thread(self.room.replication.store.deleted, node)
        if self.archive(node) != (c, who):
            raise HTTPException(403)
        records = c.catalog.samples(who)
        if not records:
            return result
        items = {v["id"]: v for v in result["items"] if v["id"] not in revoked}
        managed = set()
        for key, record in records.items():
            if not c.content.visible(record) or key in revoked:
                items.pop(key, None)
                continue
            item = studio_data.snapshot(record["value"])
            old = items.get(key)
            if old and (old["revision"] > item["revision"] or not old["shared"] or old["sha256"] != item["sha256"]):
                continue
            items[key] = item
            managed.add(key)
        result["items"] = sorted(items.values(), key=lambda v: (-v["captured"], v["id"]))
        if managed and len(managed) == len(items):
            voters = c.state.voters
            likely = {k for k in voters if k == c.me or (c.peer(k) and self.room.replica_target(c.peer(k)))}
            result.update(studio=True, writable=bool(c.clean() and majority(voters, likely)))
        return result

    def peer(self, node):
        for pk, link in self.room.links.items():
            if link["node"] == node and self.room.can_snapshot(pk) and not self.blocked(node):
                return pk, link
        raise HTTPException(404, "请刷新，来源主机已不在工作室中")

    def readable(self, pk, link):
        return self.room.links.get(pk) is link and self.room.can_snapshot(pk)

    def available(self, pk):
        detail = self.room.details.get(pk)
        return self.room.can_snapshot(pk) and self.room.connected(pk) and detail and detail["sync"].get("dataset")

    async def remote(self, pk, body, limit=MAX_DOCUMENT):
        return await self.room.file_request(pk, mesh.DATASET, limit, body=encode(body))

    async def source(self, pk, link, *, first=False):
        room, sync = self.room, self.room.replication
        detail = room.details.get(pk)
        online = room.connected(pk)
        report = sync.receipt(pk) if sync and room.links.get(pk) is link else {}
        result = dict(node=link["node"], name=(detail or {}).get("name") or link["name"], local=False,
                      place=(detail or {}).get("locationName", ""), online=online, writable=False,
                      items=[], lastSync=report.get("lastSync"), status="offline" if not online else
                      "unsupported" if pk in room.details and not self.available(pk) else "pending")
        if not first and self.available(pk):
            try:
                async with self.reads:
                    if room.links.get(pk) is not link or not self.available(pk):
                        raise HTTPException(503)
                    raw = await self.remote(pk, {"action": "list"})
                remote = studio_data.validate(json.loads(raw))
                if sync:
                    revoked = await asyncio.to_thread(sync.store.deleted, link["node"])
                    remote["items"] = [r for r in remote["items"] if r["id"] not in revoked
                                       and not studio_data.expired(r)]
                if room.links.get(pk) is not link or not self.available(pk):
                    raise HTTPException(503)
                result.update(items=remote["items"], writable=True, status="live",
                              backup=status(report, digest(remote)))
                return result
            except (*BROKEN, HTTPException):
                result["status"] = "error"
        if sync and report.get("recoverable") and self.readable(pk, link):
            try:
                offline = await asyncio.to_thread(sync.store.offline, identity(link))
                if offline and self.readable(pk, link):
                    result.update(items=offline["items"], replica=True, backup="verified")
            except BROKEN:
                result["backup"] = "damaged"
        return result

    async def index(self, *, first=False):
        await self.project()
        data = await asyncio.to_thread(self.photos.catalog)
        marker = digest(data)
        room = self.room
        here = room.identity
        peers = [(pk, link) for pk, link in room.links.items()
                 if room.can_snapshot(pk) and not self.blocked(link["node"])]
        rows = await asyncio.gather(*(self.source(k, link, first=first) for k, link in peers))
        copies = []
        sources = []
        for (pk, link), row in zip(peers, rows):
            if not self.readable(pk, link) or self.blocked(link["node"]):
                continue
            sources.append(row)
            detail = room.details.get(pk)
            other = detail and detail.get("locationName")
            report = detail["receipt"] if detail else {}
            online = room.connected(pk)
            health = status(report, marker)
            if health != "verified":
                if not online:
                    health = "offline"
                elif pk in room.details and not self.available(pk):
                    health = "unsupported"
            copies.append(dict(node=link["node"], name=(detail or {}).get("name") or link["name"],
                               place=other, different=bool(other and here.get("locationName")
                                                            and other != here["locationName"]),
                               online=online, status=health, lastSync=report.get("lastSync")))
        copies.sort(key=lambda r: not r["different"])
        local = dict(node=self.node, name=here.get("name", "本机"), place=here.get("locationName", ""),
                     local=True, online=True, writable=True, items=data["items"], copies=copies,
                     purged=len(data["purged"]))

        c, _ = self.scope(self.node)
        if c:
            local["_purged"] = data["purged"]
            present = {s["node"] for s in [local, *sources]}
            # A signed sample outlives every link, including an entry
            # explicitly removed from the live mesh. This has no peer URL.
            for who in sorted({r["source"] for r in c.catalog.records("sample")}):
                card = c.log.cards[who]
                if card["node"] not in present:
                    sources.append(dict(node=card["node"], name=card["name"], place="", local=False,
                                        online=False, writable=False, status="offline", items=[]))
                    present.add(card["node"])
        sources = await asyncio.gather(*(self.overlay(row) for row in [local, *sources]))
        return dict(sources=list(sources), retentionDays=bed_check.RETENTION // 86400)

    async def image(self, node, key, small=False):
        checked_id(key)
        room = self.room
        c, who = self.archive(node)
        if c and (record := c.catalog.samples(who).get(key)):
            if node != self.node and room.replication and key in await asyncio.to_thread(
                    room.replication.store.deleted, node):
                raise HTTPException(404, "照片已移除")
            if (self.archive(node) != (c, who) or not c.content.visible(record)
                    or node == self.node and key in await asyncio.to_thread(self.photos.tombstones)):
                raise HTTPException(404, "照片已移除")
            try:
                raw = await c.content.read(record["value"]["sha256"])
            except Conflict:
                raise HTTPException(404, "照片尚未就绪") from None
            await asyncio.to_thread(studio_data.check_image, raw)
            image = await asyncio.to_thread(thumbnail, raw) if small else raw
            if (self.archive(node) != (c, who) or record != c.catalog.samples(who).get(key)
                    or not c.content.visible(record)):
                raise HTTPException(404, "照片已变化")
            return image
        if node == self.node:
            raw = await asyncio.to_thread(self.photos.raw, key)
            return await asyncio.to_thread(thumbnail, raw) if small else raw
        else:
            pk, link = self.peer(node)
            sync = room.replication
            raw = None
            if sync:
                store = sync.store
                if key in await asyncio.to_thread(store.deleted, node):
                    raise HTTPException(404, "照片已永久删除")
                def read():
                    owner = identity(link)
                    spec = store.datasets.get(owner)
                    data = store.offline(owner) if spec else None
                    if data:
                        row = next((r for r in data["items"] if r["id"] == key), None)
                        if row:
                            return store.read(spec, row["sha256"])
                try:
                    raw = await asyncio.to_thread(read)
                except BROKEN:
                    pass
            if not raw and self.readable(pk, link) and self.available(pk):
                async with self.reads:
                    if not self.readable(pk, link):
                        raise HTTPException(404, "来源主机已变化")
                    raw = await self.remote(pk, {"action": "thumb" if small else "image", "id": key}, 320 * 1024)
                await asyncio.to_thread(studio_data.check_image, raw)
                small = False
            if not raw:
                raise HTTPException(404, "照片未同步或来源主机不可用")
            result = await asyncio.to_thread(thumbnail, raw) if small else raw
            if not self.readable(pk, link):
                raise HTTPException(404, "来源主机已变化")
            return result

    async def certified(self, node, changes, action):
        c, who = self.archive(node)
        if not c:
            if self.blocked(node):
                raise HTTPException(403)
            return False
        require(isinstance(changes, list) and 1 <= len(changes) <= MAX_BATCH
                and all(isinstance(change, dict) and change.keys() == {"id", "revision"}
                        and checked_id(change["id"]) and type(change["revision"]) is int for change in changes))
        records = c.catalog.samples(who)
        if not any(change["id"] in records for change in changes):
            if self.blocked(node):
                raise HTTPException(403)
            return False
        batch = []
        deleted = await asyncio.to_thread(self.photos.tombstones) if node == self.node else {}
        if self.room.replication and node != self.node:
            deleted = await asyncio.to_thread(self.room.replication.store.deleted, node)
        for change in changes:
            record = records.get(change["id"])
            if (self.archive(node) != (c, who) or not record or change["id"] in deleted
                    or not c.content.visible(record)):
                raise HTTPException(409, "部分照片已变化或尚未同步，请刷新后分别操作")
            batch.append(dict(ref=record["id"], revision=change["revision"]))
        try:
            await c.submit("annotate", dict(source=who, action=action, changes=batch))
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None
        if who == c.me:
            await self.project()
        return True

    async def edit(self, node, changes, action):
        if await self.certified(node, changes, action):
            return {"ok": True}
        if node == self.node:
            await asyncio.to_thread(self.photos.edit_many, changes, action, self.room.identity.get("name", "本机"))
        else:
            pk, link = self.peer(node)
            if not self.available(pk):
                raise HTTPException(409, "来源主机不可用，副本只读")
            if self.room.replication:
                removed = await asyncio.to_thread(self.room.replication.store.deleted, node)
                if isinstance(changes, list) and any(isinstance(c, dict) and c.get("id") in removed for c in changes):
                    raise HTTPException(404, "照片已永久删除")
            if not self.readable(pk, link) or not self.available(pk):
                raise HTTPException(409, "来源主机不可用，副本只读")
            raw = await self.remote(pk, {"action": "edit", "changes": changes, "value": action}, 4096)
            if json.loads(raw) != {"ok": True} or not self.readable(pk, link):
                raise HTTPException(409, "未能确认操作结果，请刷新后核对")
        return {"ok": True}

    async def export(self, selection, files):
        require(isinstance(selection, list) and 1 <= len(selection) <= MAX_BATCH)
        def select(index):
            available = {(src["node"], r["id"]): r for src in index["sources"]
                         for r in src["items"] if not r["trashed"] and (files or not r["excluded"])}
            rows = []
            for entry in selection:
                require(isinstance(entry, dict) and entry.keys() == {"id", "revision", "node"}
                        and isinstance(entry["node"], str) and type(entry["revision"]) is int)
                key = entry["node"], checked_id(entry["id"])
                row = available.pop(key, None)
                if not row or row["revision"] != entry["revision"]:
                    raise HTTPException(409, "部分照片已更改，请刷新后再导出")
                rows.append(dict(row, node=key[0], file=f"{key[0]}/{key[1]}.jpg"))
            return rows
        async with self.exports:
            # Export is explicit and revision-bound. Never export tombstones,
            # unrequested media, a print token or another host's config.
            rows = select(await self.index())
            output = tempfile.SpooledTemporaryFile(max_size=2 * 1024**2)
            try:
                with zipfile.ZipFile(output, "w") as archive:
                    archive.writestr("samples.json", encode(rows))
                    for row in rows:
                        raw = await self.image(row["node"], row["id"])
                        if row["sha256"] and sha(raw) != row["sha256"]:
                            raise HTTPException(409, "照片校验未通过，请刷新后重试")
                        await asyncio.to_thread(archive.writestr, row["file"], raw)
                select(await self.index())
                output.seek(0)
                return StreamingResponse(iter(lambda: output.read(64 * 1024), b""), media_type="application/zip",
                                         headers={"Content-Disposition": 'attachment; filename="bed-samples.zip"'},
                                         background=BackgroundTask(output.close))
            except BaseException:
                output.close()
                raise

    def install(self, admin):
        @admin.post(mesh.DATASET)
        async def shared(req: Request):
            valid = req.scope.get(mesh.TUNNEL)
            if not valid or not valid() or req.scope.get("labtender.mcp"):
                raise HTTPException(403)
            link = self.room.links[req.scope[mesh.CALLER]]
            data = await mesh.settings_body(req, limit=16384)
            action = data.get("action")
            try:
                await self.project()
                if not valid():
                    raise HTTPException(403)
                if data == {"action": "list"}:
                    reply = await asyncio.to_thread(self.photos.catalog, shared=True)
                elif action in ("thumb", "image") and data.keys() == {"action", "id"}:
                    raw = await asyncio.to_thread(self.photos.raw, checked_id(data["id"]), shared=True)
                    if action == "thumb":
                        raw = await asyncio.to_thread(thumbnail, raw)
                    reply = Response(raw, media_type="image/jpeg")
                elif action == "edit" and data.keys() == {"action", "changes", "value"}:
                    if not valid():
                        raise HTTPException(403)
                    c, who = self.scope(self.node)
                    if c and not self.scope(link["node"])[0]:
                        raise HTTPException(403)
                    if not await self.certified(self.node, data["changes"], data["value"]):
                        await asyncio.to_thread(self.photos.edit_many, data["changes"], data["value"],
                                                link["name"], shared=True)
                    reply = {"ok": True}
                else:
                    raise HTTPException(400)
                if not valid():
                    raise HTTPException(403)
                return reply
            except BROKEN:
                raise HTTPException(503, "来源主机无法读取数据集") from None

        @admin.post("/manage/dataset/{action}")
        async def dataset(req: Request, action: str):
            if req.scope.get("labtender.mcp") or mesh.TUNNEL in req.scope:
                raise HTTPException(403)
            data = await mesh.settings_body(req, limit=16384)
            try:
                if action == "list" and not data:
                    # The existing replica already handles deletions and retention.
                    # Render it first, without another persistent cache of private photos.
                    first = view_cache.mode(req) == "first"
                    data = await self.index(first=first)
                    if first:
                        pending = [row["node"] for row in data["sources"] if row.get("status") == "pending"]
                        data.update(refreshing=bool(pending), pending=pending)
                    return data
                if action == "list" and data.keys() == {"node"} and view_cache.mode(req) == "progress":
                    # Only the authenticated local dashboard can request an
                    # individual listing. Never use a peer's merged directory.
                    require(isinstance(data["node"], str) and mesh.NODE.fullmatch(data["node"]))
                    if data["node"] == self.node:
                        return {"source": (await self.index(first=True))["sources"][0]}
                    pk, link = self.peer(data["node"])
                    result = await self.source(pk, link)
                    if not self.readable(pk, link):
                        raise HTTPException(403)
                    return {"source": await self.overlay(result)}
                if action in ("image", "thumb") and data.keys() == {"node", "id"}:
                    raw = await self.image(data["node"], data["id"], action == "thumb")
                    return Response(raw, media_type="image/jpeg")
                if action == "edit" and data.keys() == {"node", "changes", "value"}:
                    return await self.edit(data["node"], data["changes"], data["value"])
                if action == "export" and data.keys() == {"selection", "files"} and type(data["files"]) is bool:
                    return await self.export(data["selection"], data["files"])
                raise HTTPException(400, "数据集请求格式有误")
            except BROKEN:
                raise HTTPException(503, "无法访问数据集，请刷新重试") from None
