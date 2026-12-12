"""Private print log. Store observations, never camera frames or executable files."""

import hashlib
import json
import logging
import sqlite3
import time
from collections import deque
from threading import Lock

ACTIVE = {"PREPARE", "RUNNING", "PAUSE", "SLICING"}
ENDED = {"FINISH", "FAILED", "CANCELLED", "CANCELED"}


def identifier(data):
    for field in ("lan_task_id", "subtask_id", "task_id"):
        value = data.get(field)
        if value not in (None, 0, "0", "", -1, "-1") and isinstance(value, (str, int)):
            return hashlib.sha256(f"{field}/{value}".encode()).hexdigest()[:24]
    return None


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
        if self.queue and all(
            self.queue[-1][k] == item[k]
            for k in ("device", "state", "task", "identity")
        ):
            item["first"] = self.queue[-1]["first"]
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
             CREATE UNIQUE INDEX IF NOT EXISTS current_print ON prints(device) WHERE open=1;
             CREATE INDEX IF NOT EXISTS printer_order ON prints(device,id);
            """)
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
    def apply(db, event):
        state = event["state"]
        active = state in ACTIVE
        if active and not event["task"]:
            return
        old = db.execute(
            "SELECT * FROM prints WHERE device=? AND open=1", (event["device"],)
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
        values = event | dict(
            errors=json.dumps(event["errors"], ensure_ascii=False),
            slice=(
                json.dumps(event["slice"], ensure_ascii=False)
                if event.get("slice")
                else None
            ),
        )
        if not old:
            db.execute(
                """INSERT INTO prints(device,printer,task,identity,state,first,seen,progress,layer,layers,errors,slice)
              VALUES(:device,:printer,:task,:identity,:state,:first,:seen,:progress,:layer,:layers,:errors,:slice)""",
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
            and not any(values[k] and not old[k] for k in ("slice", "identity"))
        ):
            return
        db.execute(
            """UPDATE prints SET printer=:printer,identity=coalesce(identity,:identity),
            state=:state,seen=:seen,progress=coalesce(:progress,progress),
            layer=coalesce(:layer,layer),layers=coalesce(:layers,layers),
            errors=:errors,slice=coalesce(:slice,slice),open=:active,ended=:ended WHERE id=:id""",
            values
            | dict(
                id=old["id"], active=active, ended=None if active else event["first"]
            ),
        )

    def page(self, online, device="", query="", before=0, limit=20):
        with self.lock:
            db = self.connection()
            result = db.execute(
                """SELECT * FROM prints WHERE (?='' OR device=?) AND
                (?=0 OR id<?) AND instr(lower(task || ' ' || printer),lower(?))>0
                ORDER BY id DESC LIMIT ?""",
                (device, device, before, before, query, limit + 1),
            ).fetchall()
            items = []
            for row in result[:limit]:
                item = dict(row)
                item.pop("identity")
                item["open"] = bool(item["open"])
                if item["open"] and item["device"] not in online:
                    item["state"] = "OFFLINE"
                item["errors"] = json.loads(item["errors"])
                item["slice"] = json.loads(item["slice"]) if item["slice"] else None
                items.append(item)
            return dict(items=items, more=len(result) > limit, error=self.error)


def collect(printers):
    batch = []
    for p in printers:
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
