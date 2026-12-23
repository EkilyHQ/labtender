"""Periodic one-hop pull. Replicas never become live data or a new replication source."""
import asyncio
import errno
import json
import logging
import sqlite3
import time

from fastapi import HTTPException, Request
from starlette.responses import Response

import mesh
from studio_mesh import display_name
from bed_check import Photos
import studio_data
from replica_data import (CHUNK, MAX_DOCUMENT, MAX_INDEX, MIB, Snapshot, encode, require, sha, stats, validate)
from replica_store import CapacityError, DEFAULT_LIMIT, Store, location

INTERVAL = 180
RETRY = 45
log = logging.getLogger("uvicorn.error")


def identity(link):
    return link["node"], sha(link["key"].encode())


MANIFESTS = (("libraryVersion", mesh.LIBRARY), ("supplyVersion", mesh.SUPPLY),
             ("studioVersion", mesh.STUDIO), ("version", mesh.BACKUP))


def revision_of(detail):
    sync = (detail or {}).get("sync", {})
    return next((sync[field] for field, _ in MANIFESTS if sync.get(field)), None)


class Replication:
    def __init__(self, room, home, history, updates, config):
        self.room, self.home, self.history, self.updates = room, home, history, updates
        limit = config.get("replica_limit_mib", DEFAULT_LIMIT // MIB)
        if type(limit) is not int or not 1 <= limit <= 1048576:
            limit = DEFAULT_LIMIT // MIB
        self.store = Store(location(home), limit * MIB)
        self.store.authorized = self.can_read
        self.store.restore_catalog()
        self.snapshot = None
        self.own = {}
        self.state = {}
        self.next_pull = {}
        self.next_scan = 0
        self.generation = 0
        self.photos = Photos(home, config)
        self.transferring = False
        self.used = None
        self.serving = asyncio.Semaphore(2)
        self.initialized = False
        self.next_verify = 0
        self.previous = set()
        room.replication = self

    def can_read(self, source):
        # Retain private recovery points after removal, but never expose them
        # through the dashboard under a new key or a revoked membership.
        return any(link["node"] == source[0] and identity(link) == source and self.room.can_snapshot(pk)
                   for pk, link in list(self.room.links.items()))

    def blocked(self):
        if self.updates.switching or self.updates.lease:
            return True
        # Do not stop backing up for hours while a print delays an update.
        # Give the installer priority as soon as local operations are idle.
        if self.updates.data["scheduled"]:
            return not self.updates.activity()
        return False

    def receipt(self, pk):
        key = identity(self.room.links[pk])
        report = dict(self.store.copies.get(key, {}))
        progress = self.state.get(key, {})
        if not self.room.connected(pk):
            return report | dict(phase="offline")
        if pk in self.room.details and self.room.details[pk] is None:
            return report | dict(phase="unsupported")
        detail = self.room.details.get(pk)
        if progress.get("phase") == "current" and (
            not detail or revision_of(detail) != report.get("version")
        ):
            return report | dict(phase="pending")
        return report | (progress or dict(phase="pending"))

    def local(self):
        # Only for this host's management UI. Never send a third node's name or status.
        targets = []
        for pk, link in self.room.links.items():
            detail = self.room.details.get(pk)
            active = self.room.connected(pk)
            receipt = dict(detail["receipt"]) if detail else {}
            if not active:
                receipt["phase"] = "offline"
            elif pk in self.room.details and detail is None:
                receipt["phase"] = "unsupported"
            elif not receipt:
                receipt["phase"] = "pending"
            elif receipt.get("phase") == "current" and receipt.get("version") != (
                    self.own.get("libraryVersion") if detail["sync"].get("libraryVersion") else
                    self.own.get("supplyVersion") if detail["sync"].get("supplyVersion") else
                    self.own.get("studioVersion") if detail["sync"].get("dataset") else self.own.get("version")):
                receipt["phase"] = "pending"
            receipt["dataset"] = bool(detail and detail["sync"].get("dataset"))
            targets.append(dict(receipt, name=display_name(link["name"], detail), node=link["node"]))
        return dict(self.own, copies=targets, used=self.used, limit=self.store.limit)

    def invalidate(self):
        self.next_scan = 0
        self.generation += 1

    def capture(self):
        with self.history.lock:
            self.history.connection()  # migrations, including on an empty host
        self.photos.expire()
        return Snapshot(self.home, self.room.identity["nodeId"])

    async def scan(self):
        try:
            generation = self.generation
            self.snapshot = await asyncio.to_thread(self.capture)
            spec = self.snapshot.spec
            self.own = dict(**stats(spec), version=sha(self.snapshot.legacy),
                            studioVersion=sha(self.snapshot.studio), supplyVersion=sha(self.snapshot.supply),
                            libraryVersion=self.snapshot.revision,
                            dataset=True, sampled=time.time())
            if "dataset" in spec["documents"]:
                self.own["datasetDigest"] = spec["documents"]["dataset"]
            self.next_scan = time.monotonic() + INTERVAL if generation == self.generation else 0
        except Exception as exc:
            self.snapshot = None
            self.own = dict(unavailable=True)
            self.next_scan = time.monotonic() + RETRY
            log.warning("Cannot prepare local backup (%s)", type(exc).__name__)

    async def sync(self, pk):
        link = self.room.links[pk]
        node, owner = key = identity(link)
        report = self.state[key] = dict(phase="verifying")
        self.transferring = True

        def valid():
            # A newly scheduled update waits for this transfer to finish. Only an
            # active installer lease, loss of the connection or revocation interrupts it.
            if (self.room.links.get(pk) is not link or not self.room.connected(pk)
                    or getattr(self.room, "congested", lambda _: False)(pk)
                    or self.updates.switching or self.updates.lease):
                raise ConnectionError("Interrupted replication")

        try:
            valid()
            detail = self.room.details[pk]
            revision = revision_of(detail)
            if detail["sync"].get("dataset"):
                # Exchange only ids belonging to this pair, even if there is
                # insufficient room for a full snapshot on either side.
                raw = await self.room.file_request(pk, mesh.PURGED, MAX_DOCUMENT)
                valid()
                deletions = json.loads(raw)
                ours = studio_data.check_tombstones(deletions["stored"])
                theirs = studio_data.check_tombstones(deletions["own"])
                if ours and await asyncio.to_thread(self.photos.reconcile, ours):
                    self.invalidate()
                if theirs and not theirs.keys() <= (await asyncio.to_thread(self.store.deleted, node)).keys():
                    await asyncio.to_thread(self.store.scrub, node, theirs)
                    await asyncio.to_thread(self.store.refresh)
                valid()
            # Prefer the oldest compatible endpoint for an identical manifest.
            path = next(url for field, url in reversed(MANIFESTS) if detail["sync"].get(field) == revision)
            raw = await self.room.file_request(pk, path, MAX_INDEX)
            valid()
            require(sha(raw) == revision)
            spec = validate(json.loads(raw), node)
            require(raw == encode(spec))
            if await asyncio.to_thread(self.store.unchanged, spec, owner):
                report["phase"] = "current"
                self.next_pull[key] = time.monotonic() + INTERVAL
                return
            valid()
            offsets = await asyncio.to_thread(self.store.prepare, spec, owner)
            sizes = spec["sizes"]
            total = sum(sizes.values())
            done = total - sum(sizes[k] - n for k, n in offsets.items())
            report.update(phase="syncing", total=total, done=done)
            metadata = spec["documents"].get("dataset")
            if metadata and metadata not in offsets:
                await asyncio.to_thread(self.store.check_incoming, spec, owner)
            for digest in sorted(offsets, key=lambda k: k != metadata):
                valid()
                start = offsets[digest]
                size = sizes[digest]
                if start == size:  # crash between the final fsync and rename
                    await asyncio.to_thread(self.store.append, digest, size, start, b"")
                for offset in range(start, size, CHUNK):
                    valid()
                    path = f"/manage/replica/{digest}/{offset}"
                    chunk = await self.room.file_request(pk, path, min(size-offset, CHUNK))
                    valid()
                    await asyncio.to_thread(self.store.append, digest, size, offset, chunk)
                    report["done"] += len(chunk)
                    # Leave the event loop and link available to live device traffic.
                    await asyncio.sleep(0.03)
                if digest == metadata:
                    await asyncio.to_thread(self.store.check_incoming, spec, owner)
            valid()
            report["phase"] = "verifying"
            await asyncio.to_thread(self.store.commit, spec, owner)
            report["phase"] = "current"
            self.next_pull[key] = time.monotonic() + INTERVAL
        except Exception as exc:
            if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                report["phase"] = "space"
                if isinstance(exc, CapacityError):
                    report.update(available=exc.available, required=exc.required)
            elif not self.room.connected(pk) or self.blocked():
                report["phase"] = "pending"
            else:
                report["phase"] = "error"
                log.warning("Replica transfer incomplete (%s)", type(exc).__name__)
            self.next_pull[key] = time.monotonic() + RETRY
            if report["phase"] in ("error", "space"):
                # Low space can prevent repair of a damaged object. Re-evaluate
                # the previous point instead of promising it is still usable.
                await asyncio.to_thread(self.store.refresh)
        finally:
            self.transferring = False
            self.used = await asyncio.to_thread(self.store.usage)

    async def tick(self):
        if not self.initialized or time.monotonic() >= self.next_verify:
            # Also check offline/revoked sources. Unchanged files reuse their
            # verified stat signature for at most a day.
            await asyncio.to_thread(self.store.refresh)
            await asyncio.to_thread(self.store.collect)
            self.used = await asyncio.to_thread(self.store.usage)
            self.initialized = True
            self.next_verify = time.monotonic() + 3600
        if self.blocked():
            return
        if time.monotonic() >= self.next_scan:
            await self.scan()
        active = set()
        def priority(entry):
            location = (self.room.details.get(entry[0]) or {}).get("locationName")
            return not location or location == self.room.identity.get("locationName", "本地工作室")

        for pk, link in sorted(list(self.room.links.items()), key=priority):
            if self.room.links.get(pk) is not link or not self.room.connected(pk):
                continue
            detail = self.room.details.get(pk)
            key = identity(link)
            if not detail or not detail["sync"].get("version"):
                self.state[key] = {"phase": "pending"}
                continue
            active.add(key)
            if key not in self.previous:
                self.next_pull.pop(key, None)
            # A changed complete source index need not wait another entire cycle.
            if (self.state.get(key, {}).get("phase") == "current"
                    and self.store.copies.get(key, {}).get("version") != revision_of(detail)):
                self.next_pull.pop(key, None)
            if time.monotonic() >= self.next_pull.get(key, 0) and not self.blocked():
                await self.sync(pk)
        self.previous = active

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception as exc:
                log.warning("Backup cycle unavailable (%s)", type(exc).__name__)
                self.own = dict(unavailable=True)
                self.initialized = False
                await asyncio.sleep(RETRY)
            await asyncio.sleep(4)

    def install(self, admin):
        def check(req):
            if not req.scope.get(mesh.TUNNEL) or not req.scope[mesh.TUNNEL]():
                raise HTTPException(403)
            if self.snapshot is None or self.updates.switching:
                raise HTTPException(503)

        @admin.get(mesh.PURGED)
        async def deletions(req: Request):
            check(req)
            node = self.room.links[req.scope[mesh.CALLER]]["node"]
            stored = await asyncio.to_thread(self.store.deleted, node)
            own = await asyncio.to_thread(self.photos.tombstones)
            check(req)
            return {"own": own, "stored": stored}

        @admin.get(mesh.BACKUP)
        @admin.get(mesh.STUDIO)
        @admin.get(mesh.SUPPLY)
        @admin.get(mesh.LIBRARY)
        async def manifest(req: Request):
            check(req)
            raw = (self.snapshot.legacy if req.url.path == mesh.BACKUP else
                   self.snapshot.studio if req.url.path == mesh.STUDIO else
                   self.snapshot.supply if req.url.path == mesh.SUPPLY else self.snapshot.raw)
            return Response(raw, media_type="application/json")

        @admin.get("/manage/replica/{digest}/{offset}")
        async def read(req: Request, digest: str, offset: int):
            check(req)
            try:
                async with self.serving:
                    check(req)
                    data = await asyncio.to_thread(self.snapshot.block, digest, offset)
                    check(req)
                    return Response(data, media_type="application/octet-stream")
            except (OSError, ValueError, TypeError, sqlite3.Error, KeyError):
                raise HTTPException(409, "备份内容已变化") from None
