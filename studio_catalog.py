"""Studio projections built from validated, versioned source events.

The catalog stores observations with provenance. They do not arm an adapter.
Legacy identifiers are only meaningful together with a source and generation.
"""
import asyncio
import copy
import hashlib
import io
import sqlite3
import time
from collections import Counter

from fastapi import HTTPException, Request

from materials import combine as combine_material
import device_templates
import template_catalog
import file_folders
import jobs
import studio_members as sm
import studio_report as reports
import studio_usage
import studio_directory
import studio_queue_view
import studio_outcomes
from studio_plans import Conflict, public_queue, require

HISTORY_BASE = 1 << 48
VALID_STATE = {"FINISH": "finished", "FAILED": "failed",
               "CANCELLED": "cancelled", "CANCELED": "cancelled"}
PRIVATE = {"token", "session", "code", "accessCode", "certificate_sha256", "authorization",
           "access_code", "password", "credential", "secret", "headers", "cookies", "key",
           "upload", "ticket", "url", "host", "serial", "path", "privateKey", "signature"}


def public(value):
    if isinstance(value, list):
        return [public(i) for i in value]
    if isinstance(value, dict):
        return {k: public(v) for k, v in value.items() if k not in PRIVATE}
    return value


def row_id(group, kind, *parts):
    return sm.digest([group, kind, *parts])


def summary(row):
    """Avoid committing a write for every telemetry tick."""
    return {k: v for k, v in row.items() if k not in
            ("at", "timestamp", "lastSeen", "remainingAt", "seen", "updated")}


def source_rows(history, identities, names, photos, configured=(), observations=None):
    """A failed read aborts the scan. Never issue an empty replacement."""
    with history.lock:
        db = history.connection()
        generation = db.execute("SELECT generation FROM studio_generation").fetchone()[0]
        events = {idx: digest for idx, digest in db.execute("SELECT id,identity FROM prints")}
        stamps = dict(db.execute("SELECT sha,stamp FROM studio_tombstones"))
        removed = set(file_folders.trashed_files(db))
        notes = [dict(r) for r in db.execute("SELECT * FROM supply_notes")]
        feeds = studio_usage.capture(db)
        # A direct send may have no queue row. An unbound receipt must not
        # become an assertion that this installation has nothing to review.
        queue_devices = history.legacy_sources(db) | set(configured)
        photos_sent = [dict(r) for r in db.execute("SELECT * FROM photo_sends ORDER BY attempt")]
    index, before = [], 0
    while True:
        page = history.page(set(names), before=before, limit=200)
        require(not page["error"])
        index.extend(page["items"])
        if not page["more"]:
            break
        before = index[-1]["id"]
    files = history.files(names, retained=True, describe=False)
    queues, pending = {}, {}
    for device in queue_devices:
        gen, queue, evidence = history.studio_source(device, observations=observations)
        require(gen == generation)
        queues[device] = dict(queue, generation=gen)
        pending[device] = evidence
    archived = {(use["device"], use["record"]): item["sha256"] for item in files for use in item["uses"]
                if use.get("kind") == "archive"}
    for row in index:
        if row["archived"] and row.get("slice"):
            if sha := archived.get((row["device"], row["id"])):
                row["slice"]["sha256"] = sha
    report = reports.local(history, identities)
    stats = {(r.connection, r.first, r.title): r.model_dump(mode="json") for r in report.rows}
    organized = file_folders.read(history, references=True)
    samples = photos.catalog(shared=True) if photos.path else dict(items=[], purged={})
    return dict(generation=generation, identities=events, rows=index, files=files, queues=queues, pending=pending, report=stats,
                labels=notes, feeds=feeds, removed=removed, stamps=stamps, organization=organized, samples=samples,
                photos_sent=photos_sent)


def published(row):
    # Existing certified numbers are chronological. Independent event
    # numbers encode identity only. Use causal order for display priority.
    return row.get("published") or [0, "", row["number"]]


def coalesce(rows):
    """A second observer is evidence only during the same physical run."""
    merged, latest = [], {}
    for record in sorted(rows, key=lambda r: r["value"]["row"]["first"]):
        value = record["value"]
        row, physical = value["row"], value["physical"]
        prev = latest.get(physical)
        if prev:
            old = prev["value"]
            before = old["row"]
            overlap = row["first"] < (before.get("ended") or before.get("seen") or 0)
            match = ((value.get("attempt") and value["attempt"] == old.get("attempt")) or
                     overlap and value["origin"] != old["origin"] and
                     (value.get("job") == old.get("job") if value.get("job") and old.get("job")
                      else before["task"] == row["task"]) and
                     ((before.get("slice") or {}).get("sha256") is None or
                      (row.get("slice") or {}).get("sha256") in (None, before["slice"]["sha256"])))
            if match:
                prev["aliases"].append([value["origin"], value["generation"], row["id"]])
                prev["numbers"].append(record["number"])
                prev["observations"].append(record["id"])
                # Preserve the first published reference if a delayed
                # observation started earlier but was only learned today.
                if published(record) < published(prev):
                    prev.update(number=record["number"], id=record["id"], published=published(record))
                if (not before["open"] and not row["open"] and old["status"] != value["status"]):
                    prev["review"] = True
                if (before["open"] and not row["open"] or before["open"] == row["open"] and
                        (row["archived"], row["seen"]) > (before["archived"], before["seen"])):
                    prev["value"] = value
                continue
        item = dict(record, observations=[record["id"]], numbers=[record["number"]], aliases=[[value["origin"], value["generation"], row["id"]]])
        latest[physical] = item
        merged.append(item)
    return merged


class Catalog:
    methods = set()

    def __init__(self, center):
        self.c = center
        self.inventory = None
        self.live = []
        self.retry_at = 0
        self.gaps = {}
        self.cache, self.history_cache, self.usage_cache = {}, None, None

    def stop(self):
        self.cache.clear()
        self.gaps.clear()
        self.history_cache = self.usage_cache = None
        self.live = []
        self.retry_at = 0

    def changed(self):
        self.cache.clear()
        self.history_cache = self.usage_cache = None
        self.retry_at = 0

    def committed(self, cmd):
        if cmd["kind"] == "annotate":
            self.retry_at = 0
        if cmd["kind"] == "compute":
            self.usage_cache = None
        if cmd["kind"] in ("catalog", "pin", "annotate", "correct", "revoke", "retire", "admit", "seed", "organize", "migrate"):
            self.cache.clear()
            self.history_cache = self.usage_cache = None

    def records(self, *types):
        if not self.c.ready():
            return []
        if types not in self.cache or "sample" in types:
            self.cache[types] = [r for r in self.c.state.records.values()
                                 if r["type"] in types and self.c.content.visible(r)]
        return self.cache[types]

    def changes(self, scan, identities, goods):
        c, state, who = self.c, self.c.state, self.c.me
        gen, group = scan["generation"], state.group
        now = int(time.time())
        changes = {}
        def add(kind, uid, value, *, observed=now, files=(), deleted=False, scope="studio"):
            prior = state.records.get(uid)
            if prior and prior["deleted"]:
                return
            value = public(value)
            files = list(files)
            if prior:
                if (observed < prior["observed"] or prior["value"] == value and
                        files == prior["files"] and deleted == prior["deleted"]):
                    return
                if kind == "history" and prior["value"]["status"] in ("finished", "cancelled", "failed", "review"):
                    if value["status"] in ("open", "review") or prior["value"]["status"] == "review":
                        return
                if kind in ("material", "slot", "device") and not deleted:
                    if summary(value) == summary(prior["value"]):
                        return
            changes[uid] = dict(id=uid, type=kind, value=value, observed=int(observed),
                                previous=prior["revision"] if prior else 0, files=files, scope=scope, deleted=deleted)

        attempts = {(v["physical"], v["name"]): k for k, v in state.attempts.items()
                    if v.get("name") and v["action"] == "start"}
        feeds = scan.get("feeds", [])
        counts = Counter(r[0] for r in feeds)
        for row in scan["rows"]:
            uid = row_id(group, "history", who, gen, row["id"])
            prior = state.records.get(uid)
            # A retired printer need not be re-created just to preserve
            # its runs. An unknown connection gets a source-scoped archive
            # identity. Never produce a device profile or a live path for it.
            physical = (prior["value"]["physical"] if prior else identities.get(row["device"]))
            if not physical:
                physical = row_id(group, "past-device", who, gen, row["device"])
            title = reports._digest(row["task"].casefold().removesuffix(".gcode.3mf"))
            stat = scan["report"].get((reports._digest(row["device"]), row["first"], title))
            value = dict(row=row, origin=who, generation=gen, physical=physical, stat=stat,
                         attempt=attempts.get((physical, row["task"].removesuffix(".gcode.3mf"))),
                         job=scan["identities"].get(row["id"]), feedCount=counts[row["id"]],
                         status=VALID_STATE.get(row["state"], "open"))
            if prior and row["open"] and prior["value"]["row"]["state"] == row["state"] and (
                    row["seen"] - prior["value"]["row"]["seen"] < 60):
                continue
            add("history", uid, value, observed=int(row["seen"]))

        for idx, seq, feed, point in feeds:
            ref = row_id(group, "history", who, gen, idx)
            uid = studio_usage.key(group, ref, seq)
            if uid not in state.records and (ref in changes or ref in state.records):
                add("usage", uid, dict(history=ref, seq=seq, feed=feed, point=point),
                    observed=int(point["stamp"]))

        for note in scan["labels"]:
            ref = row_id(group, "history", who, gen, note["print_id"])
            uid = row_id(group, "correction", ref, note["seq"], note["revision"])
            if uid not in state.records and (ref in changes or ref in state.records):
                add("correction", uid, dict(history=ref, event=note))

        for item in scan["files"]:
            sha = item["sha256"]
            if sha in state.directory.retired:
                continue
            uses = [u for u in item["uses"] if u["kind"] not in ("queue", "staged")]
            if not uses:
                continue
            uid = row_id(group, "file", who, gen, sha)
            ref = dict(sha=sha, size=item["size"])
            # Retention metadata is independent of byte availability.
            data = dict(item, uses=uses)
            ff = scan["organization"]
            stamp = ff.get("trash", {}).get(sha) or (1 if sha in scan["removed"] else 0)
            value = dict(file=data, origin=who, generation=gen, trash=stamp, name=ff.get("names", {}).get(sha))
            prior = state.records.get(uid)
            if prior and prior["value"].get("trash") != stamp:
                if ff["revision"] <= prior["value"].get("folderRevision", -1):
                    continue
            value["folderRevision"] = ff["revision"]
            add("file", uid, value, files=[ref])
        present = {f["sha256"] for f in scan["files"]}
        for sha, stamp in scan["stamps"].items():
            uid = row_id(group, "file", who, gen, sha)
            old = state.records.get(uid)
            if old and uid not in changes and not old["deleted"]:
                add("file", uid, old["value"], files=old["files"], deleted=True, observed=max(stamp, old["observed"]))
            elif not old and sha not in present:
                # Keep even pre-enrolment deletions. Scope the tombstone to
                # this installation and generation, never the digest alone.
                add("trash", uid, dict(removed="file", sha256=sha, generation=gen), deleted=True, observed=stamp)

        studio_queue_view.index_queues(c, scan, add)
        holds = copy.deepcopy(scan["organization"].get("references", {}))
        # Preserve the owner of each reference. A retired member cannot
        # rescan its frozen queue after cutover to release a stale hold.
        owners = {}
        for device, queue in scan.get("queues", {}).items():
            key = identities.get(device)
            if not key:
                continue
            for item in queue["items"]:
                sha = item.get("sha256")
                if not holds.get(sha, {}).get("queue"):
                    continue
                if state.plans.get(key, {}).get("migrated"):
                    holds[sha]["queue"] -= 1
                    if not holds[sha]["queue"]:
                        del holds[sha]["queue"]
                else:
                    mapping = owners.setdefault(sha, {})
                    mapping[key] = mapping.get(key, 0) + 1
        holds = {sha: r for sha, r in holds.items() if r}
        # A concurrent edit can make the two reads disagree. Keep the
        # anonymous hold until the next complete scan in that case.
        owners = {sha: counts for sha, counts in owners.items()
                  if sum(counts.values()) <= holds.get(sha, {}).get("queue", 0)}
        marker = row_id(group, "holds", who, gen)
        if holds or marker in state.records:
            add("directory", marker, dict(holds=holds, queueHolders=owners, generation=gen))

        seen_slots = {}
        identities_by_item = {}
        for item in goods.get("items", []) + goods.get("ribbons", []):
            physical = identities.get(item.get("deviceId")) or item.get("physical")
            archived = not physical and bool(item.get("deviceId"))
            if archived:
                physical = row_id(group, "past-device", who, gen, item["deviceId"])
            if not physical:
                continue
            ribbon = item.get("kind") == "ribbon"
            entity = ([physical, "ribbon", item.get("slot", "色带")] if ribbon else [item["id"]]
                      if item.get("identified") else [who, gen, item["deviceId"], item["id"]])
            uid = row_id(group, "material", *entity)
            old = state.records.get(uid)
            at = item.get("lastSeen") or item.get("updated") or 0
            if item.get("loaded") and not archived:
                seen_slots[(physical, item.get("slot"))] = at, uid
            identities_by_item[(physical, item["id"])] = uid
            value = dict(item, physical=physical, origin=who, generation=gen)
            value.pop("loaded", None)
            value.setdefault("remainingAt", None)
            value.setdefault("firstSeen", at)
            if old:
                prior = old["value"]
                value = (combine_material(value, prior) if prior["lastSeen"] >= at else
                         combine_material(prior, value))
                if (value["lastSeen"] - prior["lastSeen"] < 900 and
                        summary(value) | {"origin": "", "deviceId": "", "generation": ""} ==
                        summary(prior) | {"origin": "", "deviceId": "", "generation": ""}):
                    continue
            add("material", uid, value, observed=value["lastSeen"])
        for (device, slot), (at, raw) in getattr(self.inventory, "slot_observations", {}).items():
            physical = identities.get(device)
            if physical and (not raw or (physical, raw) in identities_by_item):
                seen_slots[physical, slot] = at, identities_by_item.get((physical, raw))
        for (physical, slot), (at, uid) in seen_slots.items():
            key = row_id(group, "slot", physical, slot)
            old = state.records.get(key)
            if old and (old["value"]["material"] == uid or old["value"].get("at", 0) >= at):
                continue
            add("slot", key, dict(physical=physical, material=uid, slot=slot, at=at), observed=at)

        for sample in scan["samples"]["items"]:
            if not sample.get("sha256") or not sample.get("shared"):
                continue
            ref = row_id(group, "sample", who, sample["id"])
            value = dict(sample, originKey=who, physical=identities.get(sample["device"]))
            old = state.records.get(ref)
            if old and (old["deleted"] or old["value"]["revision"] >= sample["revision"]):
                continue
            add("sample", ref, value)
        for key, stamp in scan["samples"]["purged"].items():
            ref = row_id(group, "sample", who, key)
            old = state.records.get(ref)
            if old:
                add("sample", ref, old["value"], files=old["files"], deleted=True)
            else:
                add("trash", ref, dict(removed="sample", id=key), deleted=True, observed=stamp)
        return list(changes.values())


    def for_wire(self, row):
        """Preserve v1 sample validation during a rolling private upgrade.

        Older readers require the original scope on every sample revision.
        Ownership is materialized by the v2 reducer, including on cold replay.
        """
        if row["type"] != "sample" or row["scope"] != "studio":
            return row
        c = self.c
        prior = c.state.records.get(row["id"])
        if (row["id"] in c.state.imported or
                not prior and any(c.catalog_formats.get(k) != 2 for k in c.state.active(c.log) - {c.me})):
            return dict(row, scope="borrowed", ownership="studio")
        return row

    async def commit(self, changes, stream, coverage=None):
        c = self.c
        if not changes:
            if not coverage:
                return
            prior = c.state.coverage.get(stream)
            # A signed empty scan distinguishes a data-only installation
            # from an installation whose catalogue was never received.
            if prior == dict(coverage, complete=True, source=c.me):
                return
        def page():
            pending, n = [], 0
            for row in changes:
                row = self.for_wire(row)
                size = len(sm.canonical(row))
                if pending and (n + size > 350000 or len(pending) == 200):
                    yield pending
                    pending, n = [], 0
                require(size <= 400000, "工作室记录过大，请核对源文件")
                pending.append(row)
                n += size
            if pending:
                yield pending
        pages = list(page()) or [[]]
        for i, batch in enumerate(pages):
            rev = c.state.revisions.get(stream, 0)
            data = dict(stream=stream, revision=rev, changes=batch)
            if coverage is not None:
                data["coverage"] = dict(coverage, complete=i+1 == len(pages))
            await c.submit("catalog", data)

    async def tick(self):
        c = self.c
        if time.monotonic() < self.retry_at or c.history.error:
            return
        self.retry_at = time.monotonic() + 20
        channel = c.channel
        configured_ids = {row["id"]: k for k, row in c.devices.configured().items()}
        aliases = {d["aliases"][c.me]: k for k, d in c.state.devices.items() if c.me in d.get("aliases", {})}
        identities = ({"studio_" + k[:32]: k for k in c.state.devices}
                      | aliases | configured_ids | c.devices.identities())
        names = {p.info["id"]: p.info["name"] for p in c.printers}
        photos = c.reprints.photos
        if photos.path:
            await asyncio.to_thread(photos.project, self.samples(c.me))
            require(channel is c.channel and c.clean())
        scan = await asyncio.to_thread(source_rows, c.history, identities, names, photos, configured_ids,
                                       c.devices.observed_runs())
        require(channel is c.channel and c.clean())
        goods = self.inventory.response() if self.inventory else {}
        changes = self.changes(scan, identities, goods)
        samples = [r for r in changes if r["type"] == "sample" and not r["deleted"]]
        changes = [r for r in changes if r["type"] != "sample" or r["deleted"]]
        changes.sort(key=lambda r: r["type"] != "directory")
        stream = row_id(c.log.group, "catalog", c.me, scan["generation"])
        covered = set(configured_ids.values())
        covered.update(identities[r["device"]] for r in scan["rows"] if r["device"] in identities)
        inventory = (self.inventory is not None and "items" in goods and "ribbons" in goods
                     and all(identities.get(v.get("deviceId")) or v.get("physical")
                             for v in goods["items"] + goods["ribbons"]))
        # Commit lightweight identity, queue, history and deletion evidence
        # before reading potentially gigabytes of originals from a slow disk.
        await self.commit(changes, stream, dict(generation=scan["generation"], devices=sorted(covered),
                                                inventory=inventory))
        require(channel is c.channel and c.clean())
        await self.stage_originals(scan, samples, channel)
        await self.share_versions(channel, stream)
        # Folder IDs and destructive conflicts use the control log. They
        # must not delay saving verified originals or publishing new data.
        if not c.state.streams or c.can_edit():
            await self.seed_directory(scan, channel)

    async def stage_originals(self, scan, samples, channel):
        c = self.c
        # A directory entry without its bytes is a visible protection gap.
        # Retry independently of changes to its metadata on subsequent scans.
        queued = {r["sha"] for row in self.records("directory") if row["source"] == c.me
                  and "queue" in row["value"] and not c.state.plans.get(row["value"]["physical"], {}).get("migrated")
                  for r in row["files"]}
        gaps = {}
        for item in sorted(scan["files"], key=lambda x: x["sha256"] not in queued):
            sha = item["sha256"]
            if (sha in c.state.directory.retired or c.vault.has(sha)
                    or (sha not in queued and not any(u["kind"] not in ("queue", "staged") for u in item["uses"]))):
                continue
            try:
                raw = await asyncio.to_thread(c.history.original, sha)
            except (LookupError, ValueError, sqlite3.Error, OSError):
                gaps[sha] = "file"
                continue
            require(channel is c.channel and c.clean())
            if (raw and len(raw) == item["size"] and hashlib.sha256(raw).hexdigest() == sha
                    and sha not in c.state.directory.retired and sha in c.content.entries()):
                await c.content.save(raw)
            elif sha not in c.state.directory.retired:
                gaps[sha] = "file"
        # Commit validated photos in small pages. One unreadable image
        # cannot erase or block the rest of the source inventory.
        batch = []
        stream = row_id(c.log.group, "samples", c.me, scan["generation"])
        for item in samples:
            sample = item["value"]
            try:
                raw = await asyncio.to_thread(c.reprints.photos.raw, sample["id"], shared=True)
            except (HTTPException, OSError, sqlite3.Error, ValueError):
                gaps[sample["sha256"]] = "sample"
                continue
            require(channel is c.channel and c.clean())
            if not raw or hashlib.sha256(raw).hexdigest() != sample["sha256"]:
                gaps[sample["sha256"]] = "sample"
                continue
            batch.append(dict(item, files=[await c.content.save(raw)]))
            if len(batch) >= 40:
                await self.commit(batch, stream)
                batch.clear()
        require(channel is c.channel and c.clean())
        await self.commit(batch, stream)
        if channel is c.channel:
            self.gaps = gaps

    async def seed_directory(self, scan, channel):
        c = self.c
        original = scan["generation"]
        if (c.me, original) in c.state.directory.seeds:
            return
        ff = scan["organization"]
        keys = sorted(set(ff["placements"]) | ff.get("names", {}).keys() | ff.get("trash", {}).keys())
        if (c.state.streams and not keys and not ff["folders"]
                and not ff.get("hidden") and not ff.get("pins")):
            return
        entries = {sha: dict(name=ff.get("names", {}).get(sha), folder=ff["placements"].get(sha),
                             trash=ff.get("trash", {}).get(sha)) for sha in keys}
        pages = max(1, (len(keys)+199)//200)
        for page in range(pages):
            generation = original if page + 1 == pages else sm.digest([original, page])[:32]
            if (c.me, generation) in c.state.directory.seeds:
                continue
            data = dict(generation=generation, entries={s: entries[s] for s in keys[page*200:(page+1)*200]},
                        folders=ff["folders"], hidden={str(k):v for k,v in ff.get("hidden", {}).items()},
                        pins=ff.get("pins", []) if page + 1 == pages else [])
            require(c.channel is channel and c.clean())
            await c.submit("seed", data)

    async def share_versions(self, channel, stream):
        """Versioned definitions, never subscriptions, plugins or local activations."""
        c = self.c
        changes = []
        now = int(time.time())
        def publish(kind, key, data, files=()):
            if key not in c.state.records:
                changes.append(dict(id=key, type=kind, value=data, previous=0, files=list(files),
                                    observed=now, scope="studio", deleted=False))
        for name, spec in device_templates.catalog(c.config).items():
            if template_catalog.BUILTINS.get(name) == spec:
                continue
            spec = device_templates.normalize(spec)
            version = sm.digest(spec)
            key = row_id(c.log.group, "template", name, version)
            publish("template", key, dict(templateId=name, definition=spec, version=version))
        service = getattr(c.reprints.photos, "ai", None)
        if service and service.store.path and service.store.path.exists():
            models = await asyncio.to_thread(service.store.catalog)
            require(channel is c.channel and c.clean())
            for camera, entry in models.items():
                if camera not in c.state.devices:
                    continue
                for info in entry["versions"]:
                    version = info["version"]
                    key = row_id(c.log.group, "model", camera, version)
                    if info.get("damaged") or key in c.state.records:
                        continue
                    raw = await asyncio.to_thread(service.store.raw, camera, version)
                    require(channel is c.channel and c.clean())
                    ref = await c.content.save(raw)
                    require(ref["sha"] == version)
                    publish("model", key, dict(info, camera=camera), [ref])
        require(channel is c.channel and c.clean())
        await self.commit(changes, stream)

    def templates(self, local):
        known = {sm.digest(spec) for spec in local.values()}
        result = []
        for row in reversed(self.records("template")):
            item = row["value"]
            version = item["version"]
            if version not in known:
                result.append(dict(id="studio-" + row["id"], definition=item["definition"],
                                   source="工作室 · " + version[:8], studio=True, builtin=True))
                known.add(version)
        return result

    def models(self):
        values = {r["value"]["version"]: r["value"] for r in self.records("model")}
        for _, job in self.c.work.listing():
            if job["kind"] == "train" and job["status"] == "done":
                version = job["result"]["sha"]
                values.setdefault(version, dict(version=version, camera=job["parameters"]["camera"],
                    metrics=job["details"]["metrics"], clearAllowed=job["details"]["clearAllowed"],
                    created=job["changed"]))
        return values

    def samples(self, who):
        if not self.c.ready():
            return {}
        return {r["value"]["id"]: r for r in self.c.state.records.values()
                if r["source"] == who and (r["type"] == "sample" or
                    r["type"] == "trash" and r["value"].get("removed") == "sample" and r["deleted"])}

    def corrected_history(self):
        # Raw coalescing is part of verification for existing material edits.
        # Apply late cancellation evidence only to the read model.
        if "corrected" not in self.cache:
            self.cache["corrected"] = {r["id"]: v for r in self.records("history")
                                       if (v := studio_outcomes.corrected(r))}
        return self.cache["corrected"]

    def events(self):
        if not self.c.ready():
            return []
        if self.history_cache is None:
            fixed = self.corrected_history()
            self.history_cache = coalesce(fixed.get(r["id"], r) for r in self.records("history"))
        return self.history_cache

    def last_cancellation(self, physical):
        if "cancelled" not in self.cache:
            self.cache["cancelled"] = studio_outcomes.last_cancellations(self.events())
        return self.cache["cancelled"].get(physical)

    def event_number(self, record):
        # Certified legacy position or stable studio event ID. Never reuse a local row ID.
        return HISTORY_BASE + record["number"]

    def event(self, number):
        matches = [r for r in self.events() if number - HISTORY_BASE in r["numbers"]]
        return matches[0] if len(matches) == 1 else None

    def alias(self, physical):
        c = self.c
        if p := c.devices.dynamic.get(physical):
            return p.info["id"]
        if row := c.devices.configured().get(physical):
            return row["id"]
        return "studio_" + physical[:32]

    def physical(self, device):
        if device.startswith("@"):
            node, _, native = device[1:].partition(":")
            origin = next((k for k, card in self.c.log.cards.items() if card["node"] == node), None)
            if not origin:
                return
            keys = [k for k, d in self.c.state.devices.items() if
                    d.get("aliases", {}).get(origin) == native or
                    (native == "studio_" + k[:32] and origin in self.c.state.joined)]
            return keys[0] if len(keys) == 1 else None
        return self.c.devices.local_key(device) or next(
            (k for k in self.c.state.devices if device == "studio_" + k[:32]), None)

    def project(self, entry, device=None):
        value = entry["value"]
        row = dict(value["row"], id=self.event_number(entry), studioRun=entry["id"],
                   device=device or self.alias(value["physical"]), physical=value["physical"])
        row.pop("nodeId", None)
        if row["open"]:
            # Presence of a catalog record cannot stand in for live telemetry.
            row.update(state="OFFLINE", lastState=value["row"]["state"], updated=row["seen"])
        if entry.get("review") or value["status"] == "review":
            row.update(review=True, state="UNKNOWN")
        if row.get("archived"):
            sha = (row.get("slice") or {}).get("sha256")
            row["archived"] = bool(sha and sha in self.files())
        return row

    def partial(self, physical):
        state = self.c.state
        scopes = [v for v in state.coverage.values() if physical in v["devices"]]
        configured_origins = set(state.devices.get(physical, {}).get("aliases", {}))
        return bool(configured_origins - {r["source"] for r in scopes} or any(not v["complete"] for v in scopes))

    def page(self, physical=None, *, before=0, query="", limit=20, device=None):
        rows = []
        cursor = self.event(before) if before else None
        if before and not cursor:
            return dict(items=[], more=False, error=True, localHistory=True)
        def sort_key(r):
            return r["value"]["row"]["first"], self.event_number(r)
        for r in self.events():
            value = r["value"]
            item = value["row"]
            if ((physical and value["physical"] != physical) or (cursor and sort_key(r) >= sort_key(cursor))
                    or query.casefold() not in (item["task"] + " " + item["printer"]).casefold()):
                continue
            rows.append(r)
        rows.sort(key=sort_key, reverse=True)
        return dict(items=[self.project(r, device) for r in rows[:limit]], more=len(rows) > limit,
                    error=False, localHistory=True, partial=self.partial(physical) if physical else
                    any(self.partial(k) for k in self.c.state.devices))

    def timeline(self, local, since, limit=500):
        """Reuse the same event identifiers as pagination and task cards."""
        available = {r["value"]["physical"] for r in self.events()}
        covered = available | {k for k in self.c.state.devices if not self.partial(k)}
        def identity(r):
            return r["device"], r["id"], r["first"], r["task"]
        published = {identity(r["value"]["row"]) for r in self.records("history") if r["source"] == self.c.me}
        rows = [r for r in local.get("items", []) if self.physical(r["device"]) not in covered
                and identity(r) not in published]
        fields = ("id", "device", "task", "state", "first", "seen", "ended", "open", "calibration")
        for entry in self.events():
            value = entry["value"]
            item = value["row"]
            if (value["physical"] not in covered or item["state"] in ("HELD", "QUEUED")
                    or not item["open"] and (item.get("ended") or item["seen"]) < since):
                continue
            row = self.project(entry)
            rows.append(dict(physical=value["physical"], **{k: row[k] for k in fields if k in row}))
        rows.sort(key=lambda r: (r["open"], r.get("ended") or r["seen"], r["id"]), reverse=True)
        return dict(items=rows[:limit], more=len(rows) > limit or local.get("more", False),
                    error=bool(local.get("error") and not rows), covered=sorted(covered),
                    partial=bool(local.get("error") or any(self.partial(k) for k in self.c.state.devices)))

    def archive(self, number, device=None):
        entry = self.event(number)
        if not entry or device and self.physical(device) != entry["value"]["physical"]:
            raise LookupError
        row = self.project(entry)
        if not row["archived"] or row["open"] and device:
            raise LookupError
        meta = row["slice"]
        raw = self.c.vault.read(meta["sha256"])
        return jobs.Archive(io.BytesIO(raw), meta["filename"], meta["plate"])

    def usage(self):
        if self.usage_cache is None:
            details = {(job["input"]["sha"], job["details"]["plate"]):job["details"]["detail"]
                       for _, job in self.c.work.listing()
                       if job["kind"] == "analysis" and job["status"] == "done"}
            records, fixed = self.c.state.records, self.corrected_history()
            self.usage_cache = studio_usage.Projection(records | fixed if fixed else records, details)
        return self.usage_cache

    def supply(self, number, device, after, prices):
        if (not (event := self.event(number)) or self.physical(device) != event["value"]["physical"]
                or event["value"]["row"].get("calibration")):
            raise HTTPException(404, "没有对应的工作室打印记录")
        return self.usage().detail(event, number, device, after, prices)

    async def correct(self, number, device, data, weights):
        if (set(data) != {"revision", "seq", "tag", "confirm"} or data["confirm"] is not True
                or type(data["seq"]) is not int or not isinstance(data["tag"], str)):
            raise HTTPException(422)
        current = self.supply(number, device, data["seq"]-1, {})
        if data["tag"] and not weights.public().get(data["tag"], {}).get("label"):
            raise HTTPException(409, "该卷尚未同步，请先登记无标签卷并稍后重试")
        row = next((r for r in current["events"] if r["seq"] == data["seq"]), None)
        if not row:
            raise HTTPException(409, "没有对应的供料记录")
        try:
            return await self.c.submit("correct", dict(data, run=self.event(number)["id"], event=row["event"]))
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None

    def reports(self):
        """Coalesced run/usage source for both the report and roll balances."""
        printers, rows = {}, []
        incomplete = False
        for record in self.events():
            v = record["value"]
            if record.get("review") or v["status"] == "review":
                incomplete = True
                continue
            run, _, _, conflict = self.usage().layer(record)
            if run:
                connection = reports._digest("studio:" + v["physical"])
                rows.append(run.model_copy(update=dict(connection=connection, physical=v["physical"])))
                printers[connection] = reports.Printer(name=v["row"]["printer"][:128], site="工作室",
                                                       physical=v["physical"])
                incomplete |= conflict
        return reports.Source(rows=rows, printers=printers, incomplete=incomplete)

    def covered_inventories(self):
        c = self.c
        sources = {}
        for page in c.state.coverage.values():
            who = page["source"]
            if who in c.log.cards and who in c.state.joined:
                sources.setdefault(c.log.cards[who]["node"], []).append(page)
        return {node for node, pages in sources.items()
                if all(p["complete"] and p.get("inventory") for p in pages)}

    def materials(self, data):
        out = copy.deepcopy(data)
        c = self.c
        def identity(v, source):
            if v.get("kind") == "ribbon":
                return ("ribbon", v.get("physical") or self.physical(v["deviceId"]) or v["id"], v.get("slot"))
            return ("" if v.get("identified") else source, v["id"])
        items = {identity(v, c.me): v for v in (*out["items"], *out["ribbons"])}
        for rec in self.records("material"):
            item = rec["value"]
            previous = items.get(identity(item, item["origin"]))
            if previous and previous.get("loaded"):
                # A stored observation from a faster host cannot unload a
                # verified roll. Sensorless slots can still use its last level.
                level = item.get("remaining")
                if (previous.get("remaining") is None and item.get("remainingAt")
                        and type(level) is int and 0 <= level <= 100):
                    previous.update(remaining=item.get("remaining"), remainingAt=item["remainingAt"],
                                    remainingSource=item.get("remainingSource") or item.get("device"))
                continue
            if previous and previous.get("lastSeen", 0) >= item.get("lastSeen", 0):
                continue
            who = item["origin"]
            node = c.log.cards[who]["node"]
            row = {k: v for k, v in item.items() if k not in ("origin", "generation")}
            row.update(deviceId=self.alias(item["physical"]), loaded=False, studioId=rec["id"],
                       studioNode=node if who != c.me else None, lastObserved=rec["observed"])
            if previous:
                previous.update(row)
            else:
                out["ribbons" if item.get("kind") == "ribbon" else "items"].append(row)
        return out

    def files(self):
        if "files" not in self.cache:
            files = {}
            for r in self.records("file", "attachment"):
                v = r["value"]
                sha = v["file"]["sha256"]
                prev = files.get(sha)
                if not prev or (v.get("folderRevision", 0), r["received"]) > (
                        prev["value"].get("folderRevision", 0), prev["received"]):
                    files[sha] = r
            self.cache["files"] = files
        return self.cache["files"]

    def library(self, items):
        c = self.c
        files = {f["sha256"]: f for f in items if f["sha256"] not in c.state.directory.retired}
        plans = {k: p for k, p in c.state.plans.items() if p["migrated"]}
        for f in items:
            f["uses"] = [u for u in f["uses"] if not (u["kind"] == "queue" and
                         self.physical(u["device"]) in plans)]
        for sha, rec in self.files().items():
            f = rec["value"]["file"]
            meta = files.setdefault(sha, dict(f, uses=[]))
            if c.vault.has(sha):
                meta.update(cachedOriginal=True, studioOriginal=True)
                meta.pop("snapshotOnly", None)
                meta.pop("snapshotAt", None)
                for flag in ("project", "attachment"):
                    if f.get(flag):
                        meta[flag] = True
            if not meta["uses"]:
                meta["uses"] = [dict(kind="cached", **{k: u[k] for k in
                    ("filename", "device", "printer", "plate", "at", "source", "original") if k in u})
                    for u in f["uses"]]
        for key, plan in plans.items():
            for pos, t in enumerate(plan["items"], 1):
                ref = t["file"]
                sha = ref["sha"]
                f = files.setdefault(sha, dict(sha256=sha, size=ref["size"], uses=[]))
                f.update(studioOriginal=True, cachedOriginal=c.vault.has(sha))
                f["uses"].append(dict(kind="queue", device=self.alias(key), printer=c.state.devices[key]["name"],
                    record=None, filename=t["filename"], task=t["task"], entry=t["id"], plate=t["plate"],
                    position=pos, taskId=t["taskId"], physical=key, at=c.state.tasks[t["taskId"]]["created"]))
        for key, sources in self.queue_sources().items():
            pos = 0
            for node, native in sorted(sources):
                entry = sources[node, native]
                device = native if node == c.room.identity["nodeId"] else "@" + node + ":" + native
                for item in entry["assets"].values():
                    pos += 1
                    sha = item["file"]["sha"]
                    f = files.setdefault(sha, dict(sha256=sha, size=item["file"]["size"], uses=[]))
                    if c.vault.has(sha):
                        f.update(cachedOriginal=True)
                        f.pop("snapshotOnly", None)
                        f.pop("snapshotAt", None)
                    # Replace only the exact legacy use, never another task
                    # that intentionally submitted the same bytes.
                    use = next((u for u in f["uses"] if u["kind"] == "queue" and u["device"] == device
                                and u["entry"] == item["entry"]), None)
                    if not use:
                        use = dict(kind="queue", record=None, at=entry["at"])
                        f["uses"].append(use)
                    use.update(device=self.alias(key), printer=c.state.devices[key]["name"],
                               entry=studio_queue_view.view_id(item["taskId"]), taskId=item["taskId"],
                               physical=key, position=pos, task=item["task"], plate=item["plate"],
                               filename=item["filename"])
        return [f for f in files.values() if f["uses"]]

    def organization(self, org):
        tree = self.c.state.directory
        if tree.seeds or tree.revision != studio_directory.REVISION:
            org.update(tree.view())
        else:
            org.update(studio=True, revision=tree.revision)
        refs = studio_directory.references(self.c.state)
        for sha, flags in org.get("references", {}).items():
            for phase, n in flags.items():
                if phase != "queue" or not self.c.tasks.guards:
                    refs.setdefault(sha, {})[phase] = max(n, refs.get(sha, {}).get(phase, 0))
        org.update(references=refs)
        return org

    async def organize(self, data):
        c, channel = self.c, self.c.channel
        current = await asyncio.to_thread(file_folders.read, c.history, references=True)
        require(channel is c.channel and c.clean())
        generation, _, _ = await asyncio.to_thread(c.history.studio_source, "")
        if (c.me, generation) not in c.state.directory.seeds:
            await self.seed_directory(dict(generation=generation, organization=current), channel)
            require(channel is c.channel and data.get("revision") == c.state.directory.revision,
                    studio_directory.STALE)
        body = dict(body=data, holds={})
        if data.get("action") in ("purge", "empty"):
            require(not c.history.error and not c.history.pending and not current.get("referenceError"),
                    "暂时无法核对所有任务引用，请稍后重试")
            body["holds"] = self.organization(current)["references"]
        require(channel is c.channel and c.clean())
        result = await c.submit("organize", body)
        view = self.organization(current)
        if result.get("cleanup"):
            view["cleanup"] = result["cleanup"]
        return view

    async def expire(self):
        tree = self.c.state.directory
        cutoff = time.time() - file_folders.RETENTION
        protected = studio_directory.references(self.c.state)
        roots, _ = tree.roots()
        pinned = {roots[s] for s in protected if s in roots}
        due = [k for k, t in [*tree.hidden.items(), *tree.trash.items()] if t <= cutoff and k not in pinned][:512]
        if due:
            await self.organize(dict(action="purge", revision=tree.revision,
                files=[s for s in due if isinstance(s, str)], folders=[i for i in due if type(i) is int]))

    def asset(self, sha):
        if sha in self.c.state.directory.retired:
            return
        if f := self.files().get(sha):
            return f["value"]["file"]["uses"][0]["filename"]
        if name := next((t["filename"] for t in self.c.state.tasks.values() if t["file"]["sha"] == sha), None):
            return name
        return next((a["filename"] for sources in self.queue_sources().values() for e in sources.values()
                     for a in e["assets"].values() if a["file"]["sha"] == sha), None)


    def queue_sources(self):
        return studio_queue_view.directory(self.c, self.records("directory"))

    def queued_asset(self, task_id):
        return next((entry["assets"][task_id] for sources in self.queue_sources().values()
                     for entry in sources.values() if task_id in entry["assets"]), None)

    def queued_views(self):
        from shared_devices import entity_id
        evidence = self.queue_sources()
        rows = [dict(id=self.alias(key), kind="3d", studioPhysical=key, entityId=entity_id("3d", key))
                for key in evidence]
        self.apply_queues(rows, evidence)
        return {r["studioPhysical"]: r["printQueue"] for r in rows if r.get("printQueue")}

    def apply_queues(self, rows, evidence):
        c = self.c
        # This map supplies historical IDs only. Live route qualification
        # below must still use the active signing keys.
        authors = {c.log.cards[k]["node"]: k for k in c.state.joined}
        def task_key(row, origin, queue, item):
            node, device = origin
            if (generation := queue.get("generation")) and node in authors and row.get("studioPhysical"):
                return sm.digest([c.log.group, authors[node], generation, row["studioPhysical"], device, item["id"]])

        return studio_queue_view.project(rows, c.room.identity["nodeId"], task_key=task_key, evidence=evidence)

    def dashboard(self, local, remote, name):
        from shared_devices import aggregate, entity_id
        from studio_queue_view import project
        c = self.c
        identities = c.room.shared.identities()
        rows = aggregate(local, remote, identities, name)
        local_node = c.room.identity["nodeId"]
        if not c.ready():
            return project(rows, local_node)
        by_key = {}
        authors = {c.log.active[k]["node"]: k for k in c.state.active(c.log)}
        mapping = identities | {r["id"]: r.get("physical") for r in remote}
        for row in rows:
            key = mapping.get(row["id"])
            if key in c.state.devices and row.get("kind") == c.state.devices[key]["kind"]:
                by_key.setdefault(key, []).append(row)
        now = time.time()
        writable = c.can_edit()
        for key, desc in c.state.devices.items():
            group = by_key.get(key, [])
            plan = c.state.plans.get(key)
            old = c.devices.last.get(key) or c.vault.get("last", key) or {}
            if not group:
                group.append(dict(id=self.alias(key), kind=desc["kind"], model=desc["model"],
                    name=desc["name"], panels=[], materials=[], errors=[], temperatures={},
                    online=False, connection="offline", state="OFFLINE"))
                rows.extend(group)
            has_history = not self.partial(key) or any(e["value"]["physical"] == key for e in self.events())
            for row in group:
                row["entityId"] = entity_id(desc["kind"], key)
                row["name"] = desc["name"]
                if row.get("meshNode"):
                    row["nativeName"] = desc["name"]
                row["studioHistory"] = has_history
                quality = row.get("meshQuality") or {}
                live = (row.get("online") and row.get("meshOnline") is not False
                        and row.get("meshNode", local_node) in authors and row.get("state")
                        and type(row.get("updated")) in (float, int) and not desc["rotate"]
                        and type(row.get("studioRevision")) is int and row["studioRevision"] == desc["revision"]
                        and quality.get("age", 0) < 10 and not quality.get("interrupted")
                        and 0 <= now-row["updated"] < 45)
                row["studioPhysical"] = key
                if not live:
                    if row.get("state") not in ("OFFLINE", None):
                        row["lastState"] = row["state"]
                    row.update(online=False, canReprint=False, jobId=None, connection="stale",
                               state="OFFLINE", errors=[])
                elif not writable or not plan or not plan["migrated"] or plan.get("active"):
                    row["canReprint"] = False
                if plan and plan["migrated"]:
                    row["printQueue"] = public_queue(plan)
                    row["studioPlan"] = True
                    row["studioPending"] = plan["active"]["state"] if plan.get("active") else None
            for row in group:
                if row.get("connections"):
                    for conn in row["connections"]:
                        conn["online"] = any(v["id"] == conn["id"] and v.get("online") for v in group)
                        if plan and plan["migrated"]:
                            conn["waiting"] = len(plan["items"])
            sticky = c.devices.sticky.get(key)
            best = min(group, key=lambda r: (not r.get("online"), r["id"] != sticky,
                                              bool(r.get("alternateOf")), bool(r.get("meshNode"))))
            if best.get("online"):
                c.devices.sticky[key] = best["id"]
                snapshot = {k: best[k] for k in ("updated", "progress", "state", "task", "minutes", "layer", "layers")
                            if k in best}
                snapshot["route"] = best["id"]
                # Clocks on different paths are not comparable. A real, fresh
                # fallback must survive a subsequent outage or a local rollback.
                reset = old.get("route") != best["id"] or old.get("updated", 0) > now
                if reset or snapshot["updated"] >= old.get("updated", 0):
                    if (reset or old.get("state") != snapshot["state"]
                            or snapshot["updated"] - c.devices.saved_at.get(key, 0) > 15):
                        c.vault.put("last", key, snapshot)
                        c.devices.saved_at[key] = snapshot["updated"]
                    c.devices.last[key] = snapshot
            elif old:
                if old.get("updated", 0) > c.devices.saved_at.get(key, 0):
                    c.vault.put("last", key, old)
                    c.devices.saved_at[key] = old["updated"]
                best.update(lastState=old.get("state"), state="OFFLINE", updated=old.get("updated"),
                            progress=old.get("progress"), minutes=old.get("minutes"))
            for row in group:
                if row is best:
                    row.pop("alternateOf", None)
                else:
                    row["alternateOf"] = best["id"]
        return self.apply_queues(rows, self.queue_sources())

    def resolve(self, node, device, idx=None):
        key = next((k for k, card in self.c.log.cards.items() if card["node"] == node), None)
        if not key:
            return
        if idx:
            found = [r for r in self.events() if idx - HISTORY_BASE in r["numbers"] or
                     any(author == key and n == idx for author, _, n in r["aliases"])]
            if len(found) == 1:
                r = found[0]
                physical = r["value"]["physical"]
                if device:
                    match = self.physical("@" + node + ":" + device)
                    if match != physical:
                        # An old card may address a retired connection.
                        # Resolve this one event only, never a live route.
                        if match or not any(
                                (obs := self.c.state.records[uid])["source"] == key and
                                obs["value"]["row"]["device"] == device and
                                (obs["value"]["row"]["id"] == idx or idx - HISTORY_BASE in r["numbers"])
                                for uid in r["observations"]):
                            return
                return dict(id=self.event_number(r), physical=physical, task=r["value"]["row"]["task"],
                            review=bool(r.get("review") or r["value"]["status"] == "review"))
            return
        if physical := self.physical("@" + node + ":" + device):
            return dict(physical=physical)

    def diagnostics(self):
        return dict(records=len(self.c.state.records), history=len(self.events()),
                    partialHistory=sum(self.partial(k) for k in self.c.state.devices),
                    materials=len(self.records("material")), files=len(self.files()))

    def install(self, admin):
        @admin.get("/manage/studio/history")
        async def page(request: Request, physical: str, device: str, before: int = 0, q: str = "", limit: int = 20):
            self.c.local(request)
            if not self.c.ready() or physical not in self.c.state.devices or not 1 <= limit <= 100:
                raise HTTPException(404)
            return self.page(physical, device=device, before=before, query=q[:128], limit=limit)

        @admin.get("/manage/studio/resolve")
        async def resolve(request: Request, node: str, device: str = "", record: int = 0):
            self.c.local(request)
            if self.c.ready() and (result := self.resolve(node, device, record)):
                return result
            raise HTTPException(404)

        @admin.get("/manage/studio/history/{number}")
        async def event(number: int, request: Request, device: str = "", physical: str = ""):
            self.c.local(request)
            if self.c.ready() and (current := self.event(number)):
                if physical and physical != current["value"]["physical"]:
                    raise HTTPException(404)
                return dict(self.project(current, device or None), id=number)
            raise HTTPException(404)
