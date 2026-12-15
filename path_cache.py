"""Disposable, private cache of sanitized gzip previews, never print inputs."""

import hashlib
import logging
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from threading import Lock

# Increment when Archive.paths changes the preview format or filtering rules.
VERSION = 2
BUDGET = 192 * 1024**2
RESERVE = 512 * 1024**2
log = logging.getLogger("uvicorn.error")


class PathCache:
    def __init__(self, history_path):
        self.path = (None if str(history_path) == ":memory:" else
                     Path(history_path).with_suffix(".paths.sqlite3"))
        self.build = Lock()

    def connect(self):
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        db = sqlite3.connect(self.path, timeout=0.5)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS previews (
                key TEXT PRIMARY KEY, used INTEGER, digest BLOB, data BLOB)""")
            return db
        except Exception:
            db.close()
            raise

    def lookup(self, key):
        try:
            with closing(self.connect()) as db, db:
                row = db.execute("SELECT digest,data,used FROM previews WHERE key=?", (key,)).fetchone()
                if row:
                    digest, data, used = row
                    if isinstance(data, bytes) and digest == hashlib.sha256(data).digest():
                        # Avoid a journal write for every view on flash storage.
                        if used < time.time() - 3600:
                            db.execute("UPDATE previews SET used=? WHERE key=?", (time.time(), key))
                        return data
        except (OSError, sqlite3.Error, TypeError):
            log.warning("Preview cache unavailable, rebuilding on demand")
        return None

    def store(self, key, data):
        try:
            if len(data) > BUDGET or shutil.disk_usage(self.path.parent).free < RESERVE:
                return
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM previews WHERE key=?", (key,))
                total = len(data)
                rows = db.execute("SELECT key,length(data) FROM previews ORDER BY used DESC").fetchall()
                for old, size in rows:
                    total += size
                    if total > BUDGET:
                        db.execute("DELETE FROM previews WHERE key=?", (old,))
                db.execute("INSERT INTO previews VALUES(?,?,?,?)",
                           (key, time.time(), hashlib.sha256(data).digest(), data))
        except (OSError, sqlite3.Error, TypeError):
            log.warning("Preview not cached, serving generated data")

    def read(self, obj):
        if not self.path or not obj.info["paths"]:
            return obj.paths()
        key = f'{VERSION}:{obj.info["sha256"]}:{obj.info["plate"]}'
        hit = self.lookup(key)
        if hit is not None:
            return hit
        # Serialize expensive misses, leaving hot reads independent.
        with self.build:
            hit = self.lookup(key)
            if hit is not None:
                return hit
            data = obj.paths()
            self.store(key, data)
            return data
