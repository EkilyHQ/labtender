"""Per-collector disposable copies. No foreign keys to archives, tickets or queues."""
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock

from path_cache import RESERVE, VERSION

MIB = 1024**2
DEFAULT_MIB = 2048
MAX_MIB = 65536
log = logging.getLogger("uvicorn.error")
STORAGE_ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RecursionError)


def cache_path(home):
    # Do not multiply the cache in Linux release backups. On Windows the
    # service account can only write inside the installer's private data ACL.
    if os.name != "nt" and home == Path.home() / ".config/labtender":
        return Path.home() / ".cache/labtender/shared.sqlite3"
    return home / "cache/shared.sqlite3"


def key(sha, plate, part):
    return (sha, 0, 0, part) if part == "download" else (sha, plate, VERSION, part)


class FileCache:
    def __init__(self, path):
        self.path = path
        self.lock = Lock()
        self.initialized = False
        self.authorized = None
        self.replicas = None

    def readable(self, meta, sha, replicas=None):
        if not isinstance(meta, dict) or ("pairing" in meta and
                not (self.authorized and self.authorized(meta["pairing"]))):
            return False
        # Previews rebuilt from a recovery copy (including older cache
        # entries) embed the catalog row. Only the active authorized source
        # can lend its name and plates. User-cached downloads are independent.
        if "sha256" not in meta:
            return True
        if sha != meta["sha256"] or not self.replicas:
            return False
        row = (replicas if replicas is not None else self.replicas()).get(sha)
        uses = meta.get("uses")
        return bool(row and isinstance(uses, list) and uses and all(u in row["uses"] for u in uses))

    @contextmanager
    def connection(self):
        with self.lock:
            if self.initialized and not self.path.is_file():
                self.initialized = False
            if not self.initialized:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                if not self.initialized:
                    # Return pages to the filesystem after lowering the limit.
                    db.execute("PRAGMA auto_vacuum=FULL")
                    db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, mib INTEGER)")
                    db.execute("INSERT OR IGNORE INTO settings VALUES(1,?)", (DEFAULT_MIB,))
                    db.execute("""CREATE TABLE IF NOT EXISTS copies(
                        sha TEXT, plate INTEGER, version INTEGER, part TEXT,
                        used INTEGER, size INTEGER, digest BLOB, meta BLOB, data BLOB,
                        PRIMARY KEY(sha,plate,version,part))""")
                    db.execute("CREATE INDEX IF NOT EXISTS recency ON copies(used)")
                    db.execute("""CREATE TABLE IF NOT EXISTS geometry(
                        sha TEXT PRIMARY KEY, version INTEGER, plates TEXT, checked INTEGER)""")
                    db.execute("DELETE FROM copies WHERE version NOT IN (0,?)", (VERSION,))
                    db.commit()
                    self.initialized = True
                yield db

    @staticmethod
    def stats(db):
        limit = db.execute("SELECT mib FROM settings WHERE id=1").fetchone()[0]
        used, originals = db.execute(
            "SELECT coalesce(sum(size),0), count(*) FILTER (WHERE part='download') FROM copies"
        ).fetchone()
        return dict(limitMiB=limit, used=used, originals=originals)

    @staticmethod
    def trim(db, excess):
        if excess > 0:
            for row, size in db.execute("SELECT rowid,size FROM copies ORDER BY used,rowid").fetchall():
                db.execute("DELETE FROM copies WHERE rowid=?", (row,))
                excess -= size
                if excess <= 0:
                    break

    def resize(self, mib):
        if type(mib) is not int or not 1 <= mib <= MAX_MIB:
            raise ValueError("Invalid cache limit")
        with self.connection() as db:
            db.execute("UPDATE settings SET mib=? WHERE id=1", (mib,))
            self.trim(db, self.stats(db)["used"] - mib * MIB)
            return self.stats(db)

    def index(self):
        # Listing must never read a 3MF blob or make cold files look recently used.
        try:
            with self.connection() as db:
                rows = db.execute("SELECT sha,plate,part,meta FROM copies ORDER BY used DESC").fetchall()
                stats = self.stats(db)
            items, replicas = [], None
            for sha, plate, part, meta in rows:
                try:
                    item = json.loads(meta)
                    if not isinstance(item, dict):
                        raise ValueError
                except (TypeError, ValueError, RecursionError):
                    log.warning("Skipping damaged shared file metadata")
                    continue
                if replicas is None and self.replicas and "sha256" in item:
                    replicas = self.replicas()
                if self.readable(item, sha, replicas):
                    items.append((sha, plate, part, item))
            return stats, items
        except STORAGE_ERRORS:
            log.warning("Shared file cache index unavailable")
            return None, []

    def mesh_index(self):
        try:
            with self.connection() as db:
                return {sha: json.loads(plates) for sha, plates in
                        db.execute("SELECT sha,plates FROM geometry WHERE version=1")}
        except STORAGE_ERRORS:
            return {}

    def remember_mesh(self, sha, values):
        # Derived booleans only. Losing these never affects the source file.
        try:
            with self.connection() as db:
                db.execute("INSERT OR REPLACE INTO geometry VALUES (?,1,?,?)",
                           (sha, json.dumps(values), time.time_ns()))
                db.execute("""DELETE FROM geometry WHERE rowid IN
                    (SELECT rowid FROM geometry ORDER BY checked DESC LIMIT -1 OFFSET 8192)""")
        except STORAGE_ERRORS:
            log.warning("Unable to persist model availability")

    def get(self, sha, plate, part, *, touch=True):
        try:
            with self.connection() as db:
                row = db.execute("""SELECT rowid,meta,data,digest FROM copies
                    WHERE sha=? AND plate=? AND version=? AND part=?""", key(sha, plate, part)).fetchone()
                if row:
                    rid, meta, data, digest = row
                    if (hashlib.sha256(data).digest() != digest or
                            (part == "download" and digest.hex() != sha)):
                        db.execute("DELETE FROM copies WHERE rowid=?", (rid,))
                        return None
                    item = json.loads(meta)
                    if not self.readable(item, sha):
                        return None
                    if touch:
                        db.execute("UPDATE copies SET used=? WHERE rowid=?", (time.time_ns(), rid))
                    return item, data
        except STORAGE_ERRORS:
            log.warning("Shared file cache miss after read failure")
        return None

    def put(self, sha, plate, part, meta, data, *, background=False):
        digest = hashlib.sha256(data).digest()
        if part == "download" and digest.hex() != sha:
            raise ValueError("3MF digest mismatch")
        try:
            packed = json.dumps(meta, separators=(",", ":"), allow_nan=False).encode()
            size = len(data) + len(packed)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                stats = self.stats(db)
                limit = stats["limitMiB"] * MIB
                if background and (size + stats["used"] > limit or not self.readable(meta, sha)):
                    return False
                if (size > limit or len(packed) > MIB or
                        shutil.disk_usage(self.path.parent).free < RESERVE + 2 * size):
                    return False
                db.execute("INSERT OR REPLACE INTO copies VALUES(?,?,?,?,?,?,?,?,?)",
                           (*key(sha, plate, part), time.time_ns(), size, digest, packed, data))
                self.trim(db, self.stats(db)["used"] - limit)
            return True
        except STORAGE_ERRORS:
            log.warning("Unable to cache shared file, serving directly")
            return False

    def preview(self, sha, plate):
        try:
            with self.connection() as db:
                rows = db.execute("""SELECT part,meta FROM copies
                    WHERE sha=? AND plate=? AND version=? ORDER BY used DESC""",
                                  (sha, plate, VERSION)).fetchall()
                visible = [(part, m) for part, raw in rows if self.readable(m := json.loads(raw), sha)]
                if visible:
                    return visible[0][1]["info"], {part for part, _ in visible}
        except STORAGE_ERRORS:
            log.warning("Shared preview metadata unavailable")
        return None, set()
