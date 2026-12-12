"""Private print log. Store observations, never camera frames or executable files."""

import hashlib
import io
import json
import logging
import sqlite3
import time
from collections import deque
from threading import Lock

from jobs import Archive, filename
from diagnostics import decode_history

ACTIVE = {"PREPARE", "RUNNING", "PAUSE", "SLICING"}
ENDED = {"FINISH", "FAILED", "CANCELLED", "CANCELED"}


def identifier(data):
    for field in ("lan_task_id", "subtask_id", "task_id"):
        value = data.get(field)
        if value not in (None, 0, "0", "", -1, "-1") and isinstance(value, (str, int)):
            return hashlib.sha256(f"{field}/{value}".encode()).hexdigest()[:24]
    return None


def merge_pause(prior, current):
    # An MQTT burst can contain the state, stage and code in separate patches.
    if not prior:
        return current
    pause = {k: v if v is not None else prior.get(k) for k, v in current.items()}
    pause["at"] = prior["at"]
    if prior["layer"] is not None:
        pause["layer"] = prior["layer"]
    if pause["reason"] == "requested" and prior["reason"]:
        pause["reason"] = prior["reason"]
    return pause


class Events:
    """Coalesce telemetry bursts but keep state transitions between dashboard ticks."""

    def __init__(self):
        self.queue = deque(maxlen=128)

    def put(self, info, row, data, stamp):
        state = row["state"]
        if state not in ACTIVE | ENDED | {"IDLE"}:
            return
        name = row.get("task")
        if not isinstance(name, str):
            name = ""
        item = dict(
            device=info["id"],
            printer=info.get("name", info["id"]),
            task=name[:256],
            state=state,
            identity=identifier(data),
            seen=stamp,
            progress=row["progress"],
            layer=row["layer"],
            layers=row["layers"],
            errors=row["errors"][:8],
        )
        if state == "PAUSE":
            item["pause"] = dict(
                reason=row.get("pauseReason"),
                code=row.get("statusCode"),
                layer=row["layer"],
                at=stamp,
            )
        if self.queue and all(
            self.queue[-1][k] == item[k]
            for k in ("device", "state", "task", "identity")
        ):
            item["first"] = self.queue[-1]["first"]
            if state == "PAUSE":
                item["pause"] = merge_pause(self.queue[-1]["pause"], item["pause"])
            self.queue[-1] = item
        else:
            self.queue.append(item | dict(first=stamp))

    def drain(self):
        rows = list(self.queue)
        self.queue.clear()
        return rows


class History:
    def __init__(self, path):
        self.path = path
        self.db = None
        self.lock = Lock()
        self.pending = deque(maxlen=512)
        self.error = False
        self.retry = 0

    def connection(self):
        if self.db is None:
            db = sqlite3.connect(str(self.path), timeout=1, check_same_thread=False)
            db.row_factory = sqlite3.Row
            db.executescript("""
             CREATE TABLE IF NOT EXISTS prints (
              id INTEGER PRIMARY KEY,device TEXT NOT NULL,printer TEXT NOT NULL,
              task TEXT NOT NULL,identity TEXT,state TEXT NOT NULL,first REAL NOT NULL,
              seen REAL NOT NULL,ended REAL,progress REAL,layer INTEGER,layers INTEGER,
              errors TEXT,slice TEXT,open INTEGER NOT NULL DEFAULT 1);

             CREATE TABLE IF NOT EXISTS slice_files (
                sha TEXT PRIMARY KEY, content BLOB NOT NULL);
             CREATE TABLE IF NOT EXISTS print_files (
                print_id INTEGER PRIMARY KEY REFERENCES prints(id),
                sha TEXT NOT NULL REFERENCES slice_files(sha));
             CREATE INDEX IF NOT EXISTS printer_order ON prints(device,id);
            """)
            # The one-open-task constraint applies only to 3D printers.
            with db:
                db.execute("BEGIN IMMEDIATE")
                columns = {r[1] for r in db.execute("PRAGMA table_info(prints)")}
                if "last_pause" not in columns:
                    db.execute("ALTER TABLE prints ADD COLUMN last_pause TEXT")
                if "format" not in columns:
                    db.execute("ALTER TABLE prints ADD COLUMN format TEXT")
                    db.execute("DROP INDEX IF EXISTS current_print")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS current_print
                    ON prints(device) WHERE open=1 AND format IS NULL""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS photo_identity
                    ON prints(device,identity) WHERE format IS NOT NULL""")
            self.db = db
        return self.db

    def record(self, events):
        with self.lock:
            self.pending.extend(events)
            if not self.pending or time.monotonic() < self.retry:
                return
            try:
                with self.connection() as db:
                    for event in self.pending:
                        self.apply(db, event)
                self.pending.clear()
                self.error = False
            except (OSError, sqlite3.Error):
                logging.exception("Cannot save print history")
                self.error = True
                self.retry = time.monotonic() + 30

    @staticmethod
    def apply_photo(db, event):
        stamp = event["first"]
        device = event["device"]
        missing = {row[0] for row in db.execute(
            "SELECT identity FROM prints WHERE device=? AND open=1 AND format IS NOT NULL",
            (device,),
        )}
        for job in sorted(event["photoJobs"], key=lambda j: j["first"] or j["ended"] or stamp):
            missing.discard(job["identity"])
            old = db.execute(
                "SELECT * FROM prints WHERE device=? AND identity=? AND format IS NOT NULL",
                (device, job["identity"]),
            ).fetchone()
            values = job | dict(
                printer=event["printer"], device=device, seen=stamp,
                first=job["first"] or job["ended"] or stamp,
            )
            if old is None:
                db.execute("""INSERT INTO prints
                    (device,printer,task,identity,state,first,seen,ended,open,format,errors)
                    VALUES(:device,:printer,:task,:identity,:state,:first,:seen,:ended,:open,:format,'[]')""",
                    values)
            elif old["state"] not in ENDED or not old["task"] or not old["format"]:
                if old["state"] in ENDED and job["open"]:
                    continue
                if (old["state"] == job["state"]
                        and not any(job[k] and not old[k] for k in ("task", "format", "ended"))):
                    continue
                db.execute("""UPDATE prints SET state=:state,open=:open,seen=:seen,
                    ended=coalesce(:ended,ended),task=coalesce(nullif(:task,''),task),
                    format=coalesce(nullif(:format,''),format) WHERE id=:id""",
                    values | dict(id=old["id"]))
        for uid in missing:
            db.execute("""UPDATE prints SET open=0,state='UNKNOWN'
                WHERE device=? AND identity=? AND format IS NOT NULL""", (device, uid))

    @staticmethod
    def apply(db, event):
        if "photoJobs" in event:
            return History.apply_photo(db, event)
        state = event["state"]
        active = state in ACTIVE
        if active and not event["task"]:
            return
        old = db.execute(
            "SELECT * FROM prints WHERE device=? AND open=1 AND format IS NULL", (event["device"],)
        ).fetchone()
        if old:
            changed = (event["task"] and old["task"] != event["task"]) or (
                active
                and old["identity"]
                and event["identity"]
                and old["identity"] != event["identity"]
            )
            if state == "IDLE" or changed:
                db.execute(
                    "UPDATE prints SET open=0,state='UNKNOWN' WHERE id=?", (old["id"],)
                )
                old = None
        if not active and not old:
            return
        pause = event.get("pause")
        if pause and old and old["state"] == "PAUSE" and old["last_pause"]:
            pause = merge_pause(json.loads(old["last_pause"]), pause)
        values = event | dict(
            last_pause=json.dumps(pause) if pause else None,
            errors=json.dumps(event["errors"], ensure_ascii=False),
            slice=(
                json.dumps(event["slice"], ensure_ascii=False)
                if event.get("slice")
                else None
            ),
        )
        if not old:
            db.execute(
                """INSERT INTO prints(device,printer,task,identity,state,first,seen,progress,layer,layers,errors,slice,last_pause)
              VALUES(:device,:printer,:task,:identity,:state,:first,:seen,:progress,:layer,:layers,:errors,:slice,:last_pause)""",
                values,
            )
            return
        # Flash-friendly checkpoints. Never defer terminal states or new metadata.
        if (
            active
            and event["seen"] - old["seen"] < 60
            and all(
                old[k] == values[k] for k in ("state", "progress", "errors", "printer")
            )
            and (not pause or old["last_pause"] == values["last_pause"])
            and not any(values[k] and not old[k] for k in ("slice", "identity"))
        ):
            return
        db.execute(
            """UPDATE prints SET printer=:printer,identity=coalesce(identity,:identity),
            state=:state,seen=:seen,progress=coalesce(:progress,progress),
            layer=coalesce(:layer,layer),layers=coalesce(:layers,layers),
            errors=:errors,slice=coalesce(:slice,slice),last_pause=coalesce(:last_pause,last_pause),
            open=:active,ended=:ended WHERE id=:id""",
            values
            | dict(
                id=old["id"], active=active, ended=None if active else event["first"]
            ),
        )

    def target(self, device, task):
        with self.lock:
            row = self.connection().execute(
                """SELECT id, EXISTS(SELECT 1 FROM print_files WHERE print_id=prints.id)
                   FROM prints WHERE device=? AND task=? AND open=1 AND format IS NULL""",
                (device, task),
            ).fetchone()
            return tuple(row) if row else None

    def attach(self, record, device, obj):
        # Never re-resolve a job by name after a transfer: reprints can have identical names.
        meta = {k: obj.info[k] for k in ("filename", "plate", "grams", "seconds", "size")
                if k in obj.info}
        digest = obj.info["sha256"]
        with self.lock, self.connection() as db:
            row = db.execute(
                """SELECT task,slice FROM prints WHERE id=? AND device=? AND format IS NULL""",
                (record, device),
            ).fetchone()
            if not row or filename(row["task"]) != meta["filename"]:
                raise ValueError("Wrong print")
            previous = json.loads(row["slice"] or "{}")
            if any(meta.get(k) != v for k, v in previous.items() if v is not None):
                raise ValueError("Slice metadata mismatch")
            db.execute("INSERT OR IGNORE INTO slice_files VALUES(?,?)",
                       (digest, obj.buf.getbuffer()))
            db.execute("INSERT INTO print_files VALUES(?,?)", (record, digest))
            db.execute("UPDATE prints SET slice=? WHERE id=?", (json.dumps(meta), record))

    def archived(self, record):
        with self.lock:
            row = self.connection().execute(
                """SELECT p.slice,f.sha,f.content FROM prints p
                   JOIN print_files a ON p.id=a.print_id JOIN slice_files f ON f.sha=a.sha
                   WHERE p.id=? AND p.format IS NULL""", (record,),
            ).fetchone()
        if not row:
            raise LookupError
        meta = json.loads(row["slice"])
        obj = Archive(io.BytesIO(row["content"]), meta["filename"], meta["plate"])
        if obj.info["sha256"] != row["sha"]:
            raise ValueError("Corrupt archive")
        return obj

    def page(self, online, device="", query="", before=0, limit=20):
        with self.lock:
            db = self.connection()
            result = db.execute(
                """SELECT *,EXISTS(SELECT 1 FROM print_files WHERE print_id=prints.id) AS archived FROM prints WHERE (?='' OR device=?) AND
                (?=0 OR id<?) AND instr(lower(task || ' ' || printer),lower(?))>0
                ORDER BY id DESC LIMIT ?""",
                (device, device, before, before, query, limit + 1),
            ).fetchall()
            items = []
            for row in result[:limit]:
                item = dict(row)
                item.pop("identity")
                item["archived"] = bool(item["archived"])
                if item["format"] is None:
                    item.pop("format")
                item["open"] = bool(item["open"])
                if item["open"] and item["device"] not in online:
                    item["state"] = "OFFLINE"
                item["errors"] = json.loads(item["errors"])
                pause = item.pop("last_pause")
                if pause:
                    item["lastPause"] = json.loads(pause)
                if "format" not in item:
                    decode_history(item)
                item["slice"] = json.loads(item["slice"]) if item["slice"] else None
                items.append(item)
            return dict(items=items, more=len(result) > limit, error=self.error)


def collect(printers):
    batch = []
    for p in printers:
        if hasattr(p, "drain_jobs"):
            batch_event = p.drain_jobs()
            if batch_event is not None:
                batch.append(batch_event)
            continue
        if not hasattr(p, "events"):
            continue
        with p.lock:
            rows = p.events.drain()
            if (
                rows
                and p.job.archive
                and p.job.identity
                and rows[-1]["task"] == p.job.identity[0]
                and p.job_generation == p.job.identity[2]
            ):
                info = p.job.archive.info
                rows[-1]["slice"] = {
                    k: info[k]
                    for k in ("filename", "plate", "grams", "seconds", "size")
                    if k in info
                }
            batch.extend(rows)
    return sorted(batch, key=lambda r: r["first"])
