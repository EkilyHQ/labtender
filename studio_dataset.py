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

    @property
    def node(self):
        return self.room.identity["nodeId"]

    def peer(self, node):
        for pk, link in self.room.links.items():
            if link["node"] == node:
                return pk, link
        raise HTTPException(404, "请刷新，来源主机已不在工作室中")

    def available(self, pk):
        detail = self.room.details.get(pk)
        return self.room.connected(pk) and detail and detail["sync"].get("dataset")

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
        if sync and report.get("recoverable"):
            try:
                offline = await asyncio.to_thread(sync.store.offline, identity(link))
                if offline:
                    result.update(items=offline["items"], replica=True, backup="verified")
            except BROKEN:
                result["backup"] = "damaged"
        return result

    async def index(self, *, first=False):
        data = await asyncio.to_thread(self.photos.catalog)
        marker = digest(data)
        room = self.room
        here = room.identity
        copies = []
        for pk, link in list(room.links.items()):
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

        peers = list(room.links.items())
        rows = await asyncio.gather(*(self.source(k, link, first=first) for k, link in peers))
        return dict(sources=[local, *(r for r, (k, link) in zip(rows, peers) if room.links.get(k) is link)],
                    retentionDays=bed_check.RETENTION // 86400)

    async def image(self, node, key, small=False):
        checked_id(key)
        room = self.room
        if node == self.node:
            raw = await asyncio.to_thread(self.photos.raw, key)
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
            if not raw and self.available(pk):
                async with self.reads:
                    raw = await self.remote(pk, {"action": "thumb" if small else "image", "id": key}, 320 * 1024)
                await asyncio.to_thread(studio_data.check_image, raw)
                small = False
            if not raw or room.links.get(pk) is not link:
                raise HTTPException(404, "照片未同步或来源主机不可用")
        return await asyncio.to_thread(thumbnail, raw) if small else raw

    async def edit(self, node, changes, action):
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
            raw = await self.remote(pk, {"action": "edit", "changes": changes, "value": action}, 4096)
            if json.loads(raw) != {"ok": True} or self.room.links.get(pk) is not link:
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
                    if self.room.links.get(pk) is not link:
                        raise HTTPException(403)
                    return {"source": result}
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
