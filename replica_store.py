"""Durable, content-addressed replica storage. Only complete snapshots are recoverable."""
import errno
import logging
import sqlite3
from contextlib import closing
import studio_data
import supply_backup
import library_backup
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from replica_data import (CHUNK, MAX_DOCUMENT, MAX_INDEX, MIB, NODE, SHA, catalog, check_materials,
                          check_tables, check_templates, encode, is_digest, require, sha, stats, validate)

INDEX_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RecursionError, AttributeError, IndexError)
log = logging.getLogger("uvicorn.error")
RESERVE = 512 * MIB
DEFAULT_LIMIT = 2048 * MIB
DAY = 86400
SNAP = re.compile(r"([0-9a-f]{32})\.([0-9a-f]{64})\.([0-9a-f]{64})\.json")
PENDING = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{64}\.pending")


def location(home):
    if os.name != "nt" and home == Path.home() / ".config/labtender":
        # A service upgrade must not create another full copy of remote backups.
        return Path.home() / ".local/share/labtender/replicas"
    return home / "replicas"


class CapacityError(OSError):
    def __init__(self, available, required):
        super().__init__(errno.ENOSPC, "Replica quota or free space")
        self.available, self.required = max(0, available), required


def require_space(available, required):
    if available < required:
        raise CapacityError(available, required)


def flush_directory(folder):
    if os.name != "nt":
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
            flush_directory(path.parent)
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)


def stored_spec(path):
    require(not path.is_symlink() and path.stat().st_size <= MAX_INDEX)
    raw = path.read_bytes()
    current = SNAP.fullmatch(path.name)
    if current:
        require(sha(raw) == current[3])
    else:
        require(PENDING.fullmatch(path.name))
    return validate(json.loads(raw), path.name[:32])


def retention(paths):
    """Always keep three latest points, plus a daily point for the past week."""
    ordered = sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)
    days = set()
    for index, path in enumerate(ordered):
        when = path.stat().st_mtime
        day = int(when / DAY)
        if index >= 3 and (day in days or when < time.time() - 7 * DAY):
            yield path
        days.add(day)


class Store:
    """A single writer per host. No dependence on the source or on an active pairing."""
    def __init__(self, root, limit=DEFAULT_LIMIT):
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.versions = self.root / "versions"
        self.limit = limit
        self.verified = {}
        self.checked_images = {}
        self.library = {}
        # Historical queue originals are local reads, never a current backup
        # receipt, a new replication source, or a queue that can be resumed.
        self.held_uploads = {}
        self.pending_catalog = {}
        self.authorized = None
        self.catalog_path = self.root / "catalog.sqlite3"
        self.copies = {}
        self.datasets = {}

    def initialize(self):
        for folder in (self.root, self.versions, self.objects):
            require(not folder.is_symlink())
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def blob(self, key):
        require(is_digest(key))
        return self.objects / key

    def check(self, key, size, *, force=False):
        path = self.blob(key)
        if not path.exists() or path.is_symlink():
            return False
        info = path.stat()
        if info.st_size != size:
            return False
        signature = info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        previous, stamp = self.verified.get(key, (None, 0))
        if not force and previous == signature and time.monotonic() - stamp < DAY:
            return True
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != key:
                self.verified.pop(key, None)
                return False
        self.verified[key] = signature, time.monotonic()
        return True

    def manifest_paths(self, node=None, owner=None):
        paths = []
        for p in self.versions.glob("*.json"):
            entry = SNAP.fullmatch(p.name)
            if entry and (not node or entry[1] == node) and (not owner or entry[2] == owner):
                paths.append(p)
        return sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)

    def usage(self):
        return sum(p.stat().st_size for folder in (self.objects, self.versions)
                   for p in folder.iterdir() if p.is_file() and not p.is_symlink())

    def collect(self):
        """GC never touches unsynced local data or a referenced object."""
        live = set()
        for p in self.versions.iterdir():
            if SNAP.fullmatch(p.name) or PENDING.fullmatch(p.name):
                if PENDING.fullmatch(p.name) and p.stat().st_mtime < time.time() - 7 * DAY:
                    p.unlink()
                    continue
                try:
                    live.update(stored_spec(p)["sizes"])
                except (ValueError, OSError, RecursionError):
                    # Do not lose recovery data if even one index is unreadable.
                    return
        for p in self.objects.iterdir():
            key = p.name.removesuffix(".part")
            if SHA.fullmatch(key) and key not in live and not p.is_symlink():
                p.unlink(missing_ok=True)
                self.verified.pop(key, None)

    def pending(self, spec, owner):
        require(is_digest(owner) and NODE.fullmatch(spec["node"]))
        return self.versions / f"{spec['node']}.{owner}.pending"

    def unchanged(self, spec, owner):
        # Reuse an identical, verified recovery point. Avoid an atomic file
        # replacement and several fsyncs on a Pi's SD card every idle cycle.
        current = self.copies.get((spec["node"], owner))
        revision = sha(encode(spec))
        if not current or current.get("damaged") or current.get("version") != revision:
            return False
        path = self.pending(spec, owner).with_suffix("." + revision + ".json")
        try:
            require(stored_spec(path) == spec)
            require(all(self.check(k, n) for k, n in spec["sizes"].items()))
        except (OSError, ValueError, TypeError, RecursionError):
            return False
        current["lastSync"] = time.time()
        return True

    def prepare(self, spec, owner, reserved=None):
        self.initialize()
        raw = encode(validate(spec, spec["node"]))
        # Do not evict a good point to make an unverified candidate fit.
        require_space(self.limit, sum(spec["sizes"].values()) + len(raw))
        require_space(shutil.disk_usage(self.root).free - RESERVE, len(raw))
        # Concurrent network readers share a single writer and blob directory.
        # Reserve the union of their unfinished bytes, including shared objects
        # only once. Conflicting declared lengths must not truncate a live part.
        reserved = reserved or {}
        require(all(spec["sizes"].get(k, size) == size for k, size in reserved.items()))
        pending = self.pending(spec, owner)
        sizes = reserved | spec["sizes"]
        if reserved:
            # Don't let a rejected second manifest consume bytes promised to
            # an active reader. Until it commits, count even the partial files
            # that GC might reclaim when replacing an older pending manifest.
            previous = pending.stat().st_size if pending.is_file() and not pending.is_symlink() else 0
            free = min(self.limit - self.usage() + previous, shutil.disk_usage(self.root).free - RESERVE)
            _, needed = self.resume_offsets(sizes, repair=False)
            require_space(free, needed + len(raw))
        atomic(pending, raw)
        self.collect()
        missing, needed = self.resume_offsets(sizes, repair=True)
        # The pending manifest becomes the snapshot by rename, never by copying.
        require_space(min(self.limit - self.usage(), shutil.disk_usage(self.root).free - RESERVE), needed)
        return {k: offset for k, offset in missing.items() if k in spec["sizes"]}

    def resume_offsets(self, sizes, *, repair):
        missing = {}
        for key, size in sizes.items():
            if self.check(key, size):
                continue
            part = self.blob(key).with_suffix(".part")
            require(not part.is_symlink())
            start = part.stat().st_size if part.exists() else 0
            if start > size or (start != size and start % CHUNK):
                if repair:
                    part.unlink()
                start = 0
            missing[key] = start
        return missing, sum(sizes[k] - offset for k, offset in missing.items())

    def accept_chunk(self, key, size, offset, block):
        # A faster peer can finish a common object while this GET is in flight.
        # Never append the same offset twice. Final promotion still verifies
        # the whole digest, and commit rechecks the complete manifest.
        require(0 <= offset <= size and len(block) == min(size - offset, CHUNK))
        if self.check(key, size):
            return size
        tmp = self.blob(key).with_suffix(".part")
        require(not tmp.is_symlink())
        if block and tmp.exists():
            written = tmp.stat().st_size
            if written >= offset + len(block):
                require(written <= size and (written == size or written % CHUNK == 0))
                if written == size:
                    self.append(key, size, size, b"")
                return written
        self.append(key, size, offset, block)
        return offset + len(block)

    def append(self, key, size, offset, block):
        dest = self.blob(key)
        tmp = dest.with_suffix(".part")
        require(not tmp.is_symlink() and len(block) == min(size - offset, CHUNK))
        require_space(shutil.disk_usage(self.root).free - RESERVE, len(block))
        if block:
            with os.fdopen(os.open(tmp, os.O_CREAT | os.O_APPEND | os.O_WRONLY |
                                   getattr(os, "O_BINARY", 0), 0o600), "ab") as f:
                require(os.fstat(f.fileno()).st_size == offset)
                f.write(block)
                f.flush()
                os.fsync(f.fileno())
        if offset + len(block) == size:
            with tmp.open("rb") as f:
                ok = hashlib.file_digest(f, "sha256").hexdigest() == key
            if not ok:
                tmp.unlink(missing_ok=True)
                raise ValueError("Bad object digest")
            os.replace(tmp, dest)
            self.verified.pop(key, None)
            flush_directory(self.objects)

    def read(self, spec, key):
        require(key in spec["sizes"])
        path = self.blob(key)
        require(not path.is_symlink() and path.stat().st_size == spec["sizes"][key])
        value = path.read_bytes()
        require(sha(value) == key)
        return value

    def deleted(self, node):
        require(NODE.fullmatch(node))
        path = self.versions / (node + ".purged")
        if not path.exists():
            return {}
        require(not path.is_symlink())
        return studio_data.check_tombstones(json.loads(path.read_bytes()))

    def dataset(self, spec):
        digest = spec["documents"].get("dataset")
        if digest is None:
            return {"items": [], "purged": {}}
        data = studio_data.validate(json.loads(self.read(spec, digest)), spec["images"])
        return data

    def check_incoming(self, spec, owner):
        """Read the metadata before new media. Never fetch from a resurrected index."""
        if "dataset" not in spec["documents"]:
            return
        pending = self.pending(spec, owner)
        try:
            deleted = self.deleted(spec["node"])
            data = self.dataset(spec)
            require(not any(row["id"] in deleted for row in data["items"]))
        except (ValueError, KeyError, OSError, TypeError, RecursionError):
            if pending.exists() and pending.read_bytes() == encode(spec):
                pending.unlink(missing_ok=True)
                self.collect()
            raise

    def scrub(self, node, tombstones):
        """Revoke before GC. Rewrite historical photo indexes, retaining each
        non-photo recovery point. Power loss can never republish a removed id."""
        require(NODE.fullmatch(node))
        self.initialize()
        saved = self.deleted(node)
        deleted = studio_data.check_tombstones(tombstones) | saved
        if deleted == saved:
            return
        atomic(self.versions / (node + ".purged"), encode(deleted))
        self.rewrite(node, deleted)
        self.collect()

    def rewrite(self, node, deleted):
        if not deleted:
            return
        # Also replace an interrupted transfer. A stale pending index must
        # not pin media or metadata after a permanent deletion.
        paths = self.manifest_paths(node) + list(self.versions.glob(node + ".*.pending"))
        for path in paths:
            if not (SNAP.fullmatch(path.name) or PENDING.fullmatch(path.name)):
                continue
            try:
                spec = stored_spec(path)
            except (ValueError, OSError, KeyError):
                continue
            digest = spec["documents"].get("dataset")
            if not digest:
                continue
            pending = PENDING.fullmatch(path.name)
            try:
                data = self.dataset(spec)
            except (OSError, ValueError, KeyError, TypeError):
                # An index that predates the journal and cannot be checked
                # must not pin revoked data. Preserve newer partial downloads.
                journal = self.versions / (node + ".purged")
                if pending and path.stat().st_mtime_ns <= journal.stat().st_mtime_ns:
                    path.unlink(missing_ok=True)
                continue
            retained = [r for r in data["items"] if r["id"] not in deleted]
            if len(retained) == len(data["items"]):
                continue
            if pending:
                path.unlink(missing_ok=True)
                continue
            data.update(items=retained, purged=deleted | data["purged"])
            keep = sorted({r["sha256"] for r in retained})
            for k in [digest, *spec["images"]]:
                if k not in keep:
                    del spec["sizes"][k]
            raw = encode(data)
            key = sha(raw)
            spec.update(images=keep)
            spec["documents"]["dataset"] = key
            spec["sizes"][key] = len(raw)
            validate(spec, node)
            body = encode(spec)
            target = self.pending(spec, SNAP.fullmatch(path.name)[2]).with_suffix("." + sha(body) + ".json")
            if not target.exists():
                stamp = path.stat().st_mtime_ns
                atomic(self.blob(key), raw)
                atomic(target, body)
                os.utime(target, ns=(stamp, stamp))
            if target != path:
                hold, new_hold = path.with_suffix(".hold"), target.with_suffix(".hold")
                if hold.exists():
                    if not new_hold.exists() or hold.stat().st_mtime_ns > new_hold.stat().st_mtime_ns:
                        os.replace(hold, new_hold)
                    else:
                        hold.unlink()
                path.unlink(missing_ok=True)

    def offline(self, identity):
        if self.authorized is not None and not self.authorized(identity):
            return None
        spec = self.datasets.get(identity)
        if not spec:
            return None
        deleted = self.deleted(identity[0])
        data = self.dataset(spec)
        data["items"] = [r for r in data["items"] if r["id"] not in deleted
                         and not studio_data.expired(r)]
        data["purged"].update(deleted)
        return data

    def _library(self, spec):
        key = spec["documents"].get("library")
        if key:
            return library_backup.check(json.loads(self.read(spec, key)), spec["slices"])

    def inspect(self, spec, *, force=False, placed=None):
        for key, size in spec["sizes"].items():
            require(self.check(key, size, force=force))
        doc = spec["documents"]
        history = check_tables(json.loads(self.read(spec, doc["history"])), spec)
        check_templates(json.loads(self.read(spec, doc["templates"])))
        check_materials(json.loads(self.read(spec, doc["materials"])))
        if "supply" in doc:
            supply_backup.check(json.loads(self.read(spec, doc["supply"])), history)
        organization = {}
        if "organization" in doc:
            organization = studio_data.organization(json.loads(self.read(spec, doc["organization"])), history)
        if "dataset" in doc:
            data = self.dataset(spec)
            deleted = self.deleted(spec["node"])
            require(not any(r["id"] in deleted for r in data["items"]))
            for digest in spec["images"]:
                if force or digest not in self.checked_images or self.checked_images[digest] != self.verified.get(digest):
                    studio_data.check_image(self.read(spec, digest))
                    self.checked_images[digest] = self.verified[digest]
        if placed is not None:
            # A directory can arrive *after* the queue has released its last
            # reference. Only the latest, verified owner's active folders count.
            hidden = {f for f, _ in organization.get("folders", [])}
            trashed = {k for k, _, stamp in organization.get("files", []) if stamp}
            parents = {i: p for i, p, _ in history["file_folders"]}
            visible = {0}
            for _ in range(len(parents)):
                added = {i for i, p in parents.items() if p in visible} - hidden - visible
                if not added:
                    break
                visible.update(added)
            placed.update(k for k, f in history["file_placements"] if f and f in visible and k not in trashed)
            placed.difference_update(spec["slices"])
        return catalog(history, spec, self._library(spec), organization)

    def previous_uploads(self, paths, placed):
        """Resolve only missing, organized queue files from this same node and owner.

        Older recovery points remain subject to normal retention. Never enumerate
        old archives, unplaced uploads, pending manifests, or arbitrary objects.
        """
        found = {}
        for path in paths:
            if not placed - found.keys():
                break
            try:
                spec = stored_spec(path)
                wanted = (placed - found.keys()).intersection(spec["slices"])
                if not wanted:
                    continue
                rows = check_tables(json.loads(self.read(spec, spec["documents"]["history"])), spec)
                wanted.intersection_update(k for _, _, _, _, k in rows["queued_uploads"])
                if not wanted:
                    continue
                for item in catalog(rows, spec):
                    k = item["sha256"]
                    if k in wanted and self.check(k, item["size"]):
                        found[k] = item
            except INDEX_ERRORS:
                # One damaged older version must not invalidate the new one.
                continue
        return list(found.values())

    @staticmethod
    def _receipt(path, spec, count, damaged=False):
        details = {}
        if "dataset" in spec["documents"]:
            details["datasetDigest"] = spec["documents"]["dataset"]
        return dict(**stats(spec), **details, version=SNAP.fullmatch(path.name)[3],
                    lastSync=path.stat().st_mtime, versions=count, recoverable=True, damaged=damaged)

    def _save_catalog(self):
        """Publish a complete generation only. A failed write cannot damage backups."""
        try:
            with tempfile.TemporaryDirectory(dir=self.root, prefix=".catalog-") as tmp:
                path = Path(tmp) / "catalog.sqlite3"
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE catalog(manifest TEXT PRIMARY KEY, body BLOB, checksum TEXT)")
                    db.execute("PRAGMA user_version=1")  # includes hidden originals and library roles
                    for (node, owner), items in self.library.items():
                        version = self.copies[node, owner]["version"]
                        name = f"{node}.{owner}.{version}.json"
                        body = encode(items)
                        db.execute("INSERT INTO catalog VALUES(?,?,?)",
                                   (name, body, sha(name.encode() + body)))
                path.chmod(0o600)
                os.replace(path, self.catalog_path)
                flush_directory(self.root)
        except INDEX_ERRORS:
            log.warning("Could not checkpoint replica metadata, will rebuild from manifests")

    def restore_catalog(self):
        """Bootstrap display metadata without reading any model or issuing receipts."""
        if self.root.is_symlink() or self.versions.is_symlink() or self.objects.is_symlink():
            return
        cached = {}
        if self.catalog_path.is_file() and not self.catalog_path.is_symlink():
            try:
                with closing(sqlite3.connect(self.catalog_path.resolve().as_uri()+"?mode=ro",
                                             uri=True, timeout=0.2)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    require(db.execute("PRAGMA user_version").fetchone()[0] == 1)
                    for name, body, digest in db.execute(
                            "SELECT manifest,body,checksum FROM catalog WHERE length(body)<=?", (MAX_DOCUMENT,)):
                        if sha(name.encode() + body) == digest:
                            cached[name] = body
            except INDEX_ERRORS:
                log.warning("Replica metadata index unreadable, rebuilding display from manifests")
        restored = {}
        for path in self.manifest_paths():
            key = SNAP.fullmatch(path.name).groups()[:2]
            if key in restored:
                continue
            try:
                spec = stored_spec(path)
                items = None
                if path.name in cached:
                    try:
                        items = json.loads(cached[path.name])
                        require(isinstance(items, list) and len(items) == len(spec["slices"]))
                        require({item["sha256"] for item in items} == set(spec["slices"]))
                        for item in items:
                            require(item["size"] == spec["sizes"][item["sha256"]] and item["uses"])
                            require(set(item) <= {"sha256", "size", "uses", "project", "attachment", "hidden"})
                            require(all(item[flag] is True for flag in ("project", "attachment", "hidden") if flag in item))
                            require(not (item.get("project") and item.get("attachment")))
                            for use in item["uses"]:
                                require(set(use) == {"kind","device","printer","at","filename","plate"}
                                        and use["kind"] == "cached" and use["device"].startswith("@"+key[0]+":")
                                        and isinstance(use["printer"], str)
                                        and isinstance(use["filename"], str)
                                        and (use["filename"].lower().endswith(".3mf")
                                             or spec["format"] == 4 and library_backup.filename(use["filename"])
                                             and (item.get("attachment") or item.get("project")
                                                  and use["filename"].lower().endswith(".stl")))
                                        and type(use["plate"]) is int and 1 <= use["plate"] <= 9999
                                        and type(use["at"]) in (int, float) and abs(use["at"]) < float("inf"))
                    except INDEX_ERRORS:
                        items = None
                if items is None:
                    # Upgrade, interrupted commit, or invalid SQLite. Only parse the
                    # digest-checked metadata documents. Full blob validation runs later.
                    raw = self.read(spec, spec["documents"]["history"])
                    history = check_tables(json.loads(raw), spec)
                    org = spec["documents"].get("organization")
                    folders = studio_data.organization(json.loads(self.read(spec, org)), history) if org else {}
                    items = catalog(history, spec, self._library(spec), folders)
                restored[key] = (path.stat().st_mtime, items)
            except INDEX_ERRORS:
                continue
        self.pending_catalog = restored

    def pending_index(self):
        for key, (stamp, items) in self.pending_catalog.items():
            if key not in self.library and (self.authorized is None or self.authorized(key)):
                for item in items:
                    if not item.get("hidden"):
                        yield item, stamp

    def index(self):
        result = {}
        for library in (self.library, self.held_uploads):
            for key, items in library.items():
                if self.authorized is None or self.authorized(key):
                    for item in items:
                        if not item.get("hidden"):
                            result.setdefault(item["sha256"], item)
        return result

    def original(self, key):
        item = self.index().get(key)
        if item:
            try:
                data = self.read({"sizes": {key: item["size"]}}, key)
                if self.index().get(key) is item:
                    return data, item["uses"][0]["filename"]
            except (ValueError, OSError):
                return None

    def refresh(self):
        self.initialize()
        for journal in self.versions.glob("*.purged"):
            if NODE.fullmatch(journal.stem):
                self.rewrite(journal.stem, self.deleted(journal.stem))
        by_source = {}
        for path in self.manifest_paths():
            by_source.setdefault(SNAP.fullmatch(path.name).groups()[:2], []).append(path)
        library, copies, datasets, held = {}, {}, {}, {}
        for key, paths in by_source.items():
            for i, path in enumerate(paths):
                try:
                    spec = stored_spec(path)
                    placed = set()
                    items = self.inspect(spec, placed=placed)
                    receipt = self._receipt(path, spec, len(paths), i > 0)
                    last = self.copies.get(key, {})
                    if last.get("version") == receipt["version"]:
                        receipt["lastSync"] = max(last["lastSync"], receipt["lastSync"])
                    copies[key] = receipt
                    library[key] = items
                    if not i and placed:
                        held[key] = self.previous_uploads(paths[1:], placed)
                    if "dataset" in spec["documents"]:
                        datasets[key] = spec
                    break
                except (OSError, ValueError, TypeError, KeyError, RecursionError, AttributeError):
                    continue
            else:
                copies[key] = dict(recoverable=False, damaged=True, versions=len(paths))
        # Readers keep the previous catalog throughout a potentially long disk scan.
        self.library, self.copies, self.datasets = library, copies, datasets
        self.held_uploads = held
        self.pending_catalog = {}
        self._save_catalog()

    def commit(self, spec, owner):
        placed = set()
        items = self.inspect(spec, placed=placed)
        pending = self.pending(spec, owner)
        require(encode(spec) == pending.read_bytes())
        path = pending.with_suffix("." + sha(encode(spec)) + ".json")
        # A busy printer can rotate through three revisions in a few minutes.
        # Keep the last point containing a removed original for at least a week
        # from the deletion, even if that point was made long before today.
        key = spec["node"], owner
        tombstones = self.dataset(spec)["purged"]
        if tombstones:
            deleted = self.deleted(key[0])
            require(deleted.keys() <= tombstones.keys())
            if tombstones != deleted:
                atomic(self.versions / (key[0] + ".purged"), encode(tombstones))
        previous = self.copies.get(key, {})
        if previous.get("recoverable"):
            old = pending.with_suffix("." + previous["version"] + ".json")
            if any(item["sha256"] not in spec["sizes"] for item in self.library.get(key, [])):
                atomic(old.with_suffix(".hold"), b"")
        # Identical content refreshes the timestamp, without adding another point.
        os.utime(pending, None)
        os.replace(pending, path)
        flush_directory(self.versions)
        if tombstones:
            self.rewrite(key[0], tombstones)
        paths = self.manifest_paths(spec["node"], owner)
        for old in retention(paths):
            if old != path:
                hold = old.with_suffix(".hold")
                if hold.exists() and hold.stat().st_mtime > time.time() - 7 * DAY:
                    continue
                old.unlink()
                hold.unlink(missing_ok=True)
        kept = self.manifest_paths(*key)
        uploads = self.previous_uploads([p for p in kept if p != path], placed)
        self.held_uploads = {**self.held_uploads, key: uploads}
        self.library = {**self.library, key: items}
        if "dataset" in spec["documents"]:
            self.datasets[key] = spec
        else:
            self.datasets.pop(key, None)
        self.copies[key] = self._receipt(path, spec, len(kept))
        self._save_catalog()
        self.collect()
