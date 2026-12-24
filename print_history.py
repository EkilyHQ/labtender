"""Private print log, original slices and per-device dispatch timestamps."""

import hashlib
import io
import json
import logging
import re
import secrets
import sqlite3
import time
from collections import deque
from threading import Lock

import feed_tracker
from path_cache import PathCache
from jobs import Archive, LIMIT, filename
from slice_info import read_slices
from telemetry import integer
from diagnostics import CANCEL, FAILED, HMS_MESSAGE, decode_history, number_code

ACTIVE = {"PREPARE", "RUNNING", "PAUSE", "SLICING"}
ENDED = {"FINISH", "FAILED", "CANCELLED", "CANCELED"}
JOB_IDS = ("lan_task_id", "subtask_id", "task_id")


def identifier(data):
    for field in JOB_IDS:
        value = data.get(field)
        if value not in (None, 0, "0", "", -1, "-1") and isinstance(value, (str, int)):
            return hashlib.sha256(f"{field}/{value}".encode()).hexdigest()[:24]
    return None


def matching_counters(prior, layer, layers, progress):
    """Terminal packets can clear counters, but must not contradict known values."""
    return all(v in (None, 0, prior.get(k)) for k, v in
               (("layer", layer), ("layers", layers), ("progress", progress)))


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


class QueueConflict(Exception):
    """The operator must see the latest order before changing it."""


class Events:
    """Coalesce telemetry bursts but keep state transitions between dashboard ticks."""

    def __init__(self):
        self.queue = deque(maxlen=128)
        self.terminal = None
        self.new_session()

    def new_session(self):
        self.session = secrets.token_hex(8)
        self.previous = None
        self.clock = feed_tracker.Clock()

    def restore_cancel(self, data, stamp):
        """A fresh subscription discards MQTT fields, including dismissed codes."""
        prior = self.terminal
        if not prior or prior["state"] != "CANCELLED":
            return
        if data.get("gcode_state") != "FAILED" or number_code(data.get("print_error")) != 0:
            return
        name = data.get("subtask_name") or data.get("gcode_file")
        if name and name != prior["task"]:
            return
        uid = identifier(data)
        if uid or prior["identity"]:
            if uid != prior["identity"] or not matching_counters(
                    prior, integer(data.get("layer_num")), integer(data.get("total_layer_num")),
                    integer(data.get("mc_percent"))):
                return
        else:
            # Some A1 jobs have no usable ID. Never trust the filename alone.
            if not (name and 0 <= stamp - prior["seen"] < 45
                    and prior["layer"] and prior["layers"]
                    and integer(data.get("layer_num")) == prior["layer"]
                    and integer(data.get("total_layer_num")) == prior["layers"]):
                return
        data["gcode_state"] = "CANCELLED"

    def put(self, info, row, data, stamp, rolls=None, *, track=False, feed=None, line=None):
        state = row["state"]
        if state == "IDLE" and number_code(data.get("print_error")) == CANCEL:
            # A device can go straight to idle after cancellation.
            state = "CANCELLED"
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
            first=stamp,
            progress=row["progress"],
            layer=row["layer"],
            layers=row["layers"],
            errors=row["errors"][:8],
        )
        if track:
            item["session"] = self.session
            # A restart or subscription gap can hide an entire spool change.
            continuous = (self.clock.task and (not name or name == self.clock.task)
                          and not (self.clock.identity and item["identity"]
                                   and self.clock.identity != item["identity"]))
            item["gap"] = bool(continuous and self.previous is not None
                               and not 0 <= stamp - self.previous <= 60)
            item["late"] = state == "PAUSE" or (state == "RUNNING" and (
                (item["layer"] or 0) > 1 or (item["progress"] or 0) > 1
                or (item["layer"] is None and item["progress"] is None)))
            self.previous = stamp if state in ACTIVE else None
            self.clock.track(item, data, feed, line)
        elif state == "RUNNING" and rolls:
            item["rolls"] = rolls
        prior = self.terminal
        same = prior and all(
            prior[key] == item[key] for key in ("device", "task", "identity")
        )
        if same and prior["state"] == "FAILED" and state == "CANCELLED":
            # Match the first terminal report, even across multiple database flushes.
            item["corrects"] = prior["first"]
        if row["state"] not in ("FAILED", "CANCELLED"):
            self.terminal = None
        elif same and prior["state"] == state:
            prior["seen"] = stamp
        else:
            self.terminal = item.copy()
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
            if "corrects" in self.queue[-1]:
                item["corrects"] = self.queue[-1]["corrects"]
            if state == "PAUSE":
                item["pause"] = merge_pause(self.queue[-1]["pause"], item["pause"])
            if "rolls" in self.queue[-1]:
                item["rolls"] = item.get("rolls", set()) | self.queue[-1]["rolls"]
            if track:
                prior = self.queue[-1]
                item["gap"] |= prior.get("gap", False) or prior.get("session") != self.session
                item["late"] = prior.get("late", True)
                changes = prior.get("feeds", [])
                if item.get("feeds"):
                    if len(changes) >= 128:
                        item["gap"] = True
                    else:
                        changes.extend(item["feeds"])
                item["feeds"] = changes
                item["windows"] = (prior.get("windows", []) + item.get("windows", []))[-128:]
            self.queue[-1] = item
        else:
            self.queue.append(item)

    def drain(self):
        rows = list(self.queue)
        self.queue.clear()
        return rows


class History:
    def __init__(self, path):
        self.path = path
        self.db = None
        self.lock = Lock()
        self.paths = PathCache(path)
        self.launches = None
        self.studio_tasks = None
        self.stats_pending = {}
        self.split_cache = {}  # Small derived portions only, never expanded path indexes.
        self.stats_dirty = True
        self.match_revision = 0
        self.previews = deque(maxlen=32)
        self.spec_lock = Lock()
        self.slice_specs = {}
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
             CREATE TABLE IF NOT EXISTS library_slices (sha TEXT PRIMARY KEY);
             CREATE TRIGGER IF NOT EXISTS remove_library_slice AFTER DELETE ON slice_files
                BEGIN DELETE FROM library_slices WHERE sha=OLD.sha; END;
             CREATE TABLE IF NOT EXISTS model_projects (
                sha TEXT PRIMARY KEY, filename TEXT NOT NULL, model TEXT NOT NULL,
                plates TEXT NOT NULL, stamp REAL NOT NULL);
             CREATE TRIGGER IF NOT EXISTS remove_model_project AFTER DELETE ON slice_files
                BEGIN DELETE FROM model_projects WHERE sha=OLD.sha; END;
             CREATE TABLE IF NOT EXISTS run_rolls (
                print_id INTEGER NOT NULL, kind TEXT NOT NULL, rgb TEXT NOT NULL, tag TEXT NOT NULL,
                PRIMARY KEY(print_id,kind,rgb,tag));
             CREATE TRIGGER IF NOT EXISTS remove_run_rolls AFTER DELETE ON prints
                BEGIN DELETE FROM run_rolls WHERE print_id=OLD.id; END;
             CREATE TABLE IF NOT EXISTS plate_stats (
                sha TEXT NOT NULL, plate INTEGER NOT NULL, version INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY (sha,plate));
             CREATE TRIGGER IF NOT EXISTS remove_plate_stats AFTER DELETE ON slice_files
                BEGIN
                    DELETE FROM plate_stats WHERE sha=OLD.sha;
                END;
             CREATE TABLE IF NOT EXISTS plate_usage (
                sha TEXT NOT NULL, plate INTEGER NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(sha,plate));
             CREATE TRIGGER IF NOT EXISTS remove_usage AFTER DELETE ON slice_files
                BEGIN DELETE FROM plate_usage WHERE sha=OLD.sha; END;
             CREATE TABLE IF NOT EXISTS analysis_queue (
                sha TEXT NOT NULL, plate INTEGER NOT NULL, version INTEGER NOT NULL,
                queued INTEGER NOT NULL, retry INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(sha,plate,version));
             CREATE TRIGGER IF NOT EXISTS remove_analysis AFTER DELETE ON slice_files
                BEGIN DELETE FROM analysis_queue WHERE sha=OLD.sha; END;
             CREATE TABLE IF NOT EXISTS print_files (
                print_id INTEGER PRIMARY KEY REFERENCES prints(id),
                sha TEXT NOT NULL REFERENCES slice_files(sha));
             CREATE TABLE IF NOT EXISTS slice_proofs (
                print_id INTEGER NOT NULL, sha TEXT NOT NULL, plate INTEGER NOT NULL, model TEXT NOT NULL,
                PRIMARY KEY(print_id,sha,plate,model));
             CREATE TABLE IF NOT EXISTS removed_archives (
                print_id INTEGER PRIMARY KEY);
             CREATE TABLE IF NOT EXISTS folder_revision (
                id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
             INSERT OR IGNORE INTO folder_revision VALUES(1,0);
             CREATE TABLE IF NOT EXISTS studio_pins (
                key TEXT PRIMARY KEY, stamp INTEGER NOT NULL, pinned INTEGER NOT NULL);
             CREATE TABLE IF NOT EXISTS file_folders (
                id INTEGER PRIMARY KEY, parent INTEGER NOT NULL, name TEXT NOT NULL);
             CREATE TABLE IF NOT EXISTS file_placements (
                sha TEXT PRIMARY KEY, folder INTEGER NOT NULL);
             CREATE TABLE IF NOT EXISTS file_info (
                sha TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', trashed INTEGER NOT NULL DEFAULT 0);
             CREATE TABLE IF NOT EXISTS hidden_folders (
                id INTEGER PRIMARY KEY, trashed INTEGER NOT NULL);
             CREATE TABLE IF NOT EXISTS studio_tombstones (
                sha TEXT PRIMARY KEY, stamp INTEGER NOT NULL);
             CREATE TRIGGER IF NOT EXISTS studio_removed AFTER DELETE ON slice_files
                BEGIN INSERT OR REPLACE INTO studio_tombstones VALUES(OLD.sha,CAST(strftime('%s','now') AS INTEGER)); END;
             CREATE TABLE IF NOT EXISTS studio_generation (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), generation TEXT NOT NULL);
             INSERT OR IGNORE INTO studio_generation VALUES(1,lower(hex(randomblob(16))));
             CREATE TABLE IF NOT EXISTS print_queues (
                device TEXT PRIMARY KEY, revision INTEGER NOT NULL, items TEXT NOT NULL);
             CREATE TABLE IF NOT EXISTS queued_uploads (
                device TEXT NOT NULL, entry INTEGER NOT NULL, filename TEXT NOT NULL,
                plate INTEGER NOT NULL, sha TEXT NOT NULL, content BLOB NOT NULL,
                PRIMARY KEY (device,entry));
             CREATE TABLE IF NOT EXISTS queued_file_info (
                device TEXT NOT NULL, entry INTEGER NOT NULL, info TEXT NOT NULL,
                PRIMARY KEY (device,entry));
             CREATE TRIGGER IF NOT EXISTS remove_queued_info AFTER DELETE ON queued_uploads
                BEGIN
                    DELETE FROM queued_file_info WHERE device=OLD.device AND entry=OLD.entry;
                END;
             CREATE TABLE IF NOT EXISTS dispatched_files (
                device TEXT PRIMARY KEY,sha TEXT NOT NULL,task TEXT NOT NULL,entry INTEGER,sent REAL NOT NULL);
             CREATE TABLE IF NOT EXISTS readback_receipts (
                device TEXT PRIMARY KEY, task TEXT NOT NULL, sha TEXT NOT NULL, plate INTEGER NOT NULL,
                model TEXT NOT NULL, sent REAL NOT NULL, selection TEXT);
             CREATE TRIGGER IF NOT EXISTS expire_readback AFTER DELETE ON dispatched_files
                BEGIN DELETE FROM readback_receipts WHERE device=OLD.device; END;
             CREATE TABLE IF NOT EXISTS recycled_files (
                sha TEXT PRIMARY KEY,last_print INTEGER NOT NULL,device TEXT,filename TEXT,plate INTEGER,stamp INTEGER);
             CREATE TABLE IF NOT EXISTS reprint_sends (
                device TEXT PRIMARY KEY, sent REAL NOT NULL);
             CREATE TABLE IF NOT EXISTS photo_sends (
                attempt TEXT PRIMARY KEY, physical TEXT NOT NULL, sha TEXT NOT NULL,
                media TEXT NOT NULL, sent INTEGER NOT NULL, job INTEGER);
             CREATE UNIQUE INDEX IF NOT EXISTS pending_photo ON photo_sends(physical) WHERE job IS NULL;
             CREATE INDEX IF NOT EXISTS printer_order ON prints(device,id);
            """)
            db.executescript(feed_tracker.DDL)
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
                # Keep finished history unchanged. A run crossing the upgrade
                # cannot be reconstructed from only the remaining layers.
                db.execute("""INSERT OR IGNORE INTO run_supply(print_id,session,partial)
                           SELECT id,'migration',1 FROM prints WHERE open=1 AND format IS NULL""")
            self.db = db
            if self.paths.path and not self.previews:
                # Recover recent work if the service stopped before its idle tick.
                self.previews.extend((row[0], None) for row in db.execute(
                    "SELECT print_id FROM print_files ORDER BY print_id DESC LIMIT 4"))
        return self.db

    def last_cancellation(self, device):
        """Return only the most recent 3D outcome, never an older same-name run."""
        with self.lock:
            saved = self.connection().execute(
                """SELECT device, state, task, identity, layer, layers, progress, seen, errors
                   FROM prints WHERE device=? AND format IS NULL ORDER BY id DESC LIMIT 1""",
                (device,),
            ).fetchone()
            if saved:
                row = dict(saved)
                row["errors"] = json.loads(row["errors"])
                decode_history(row)
                if row["state"] == "CANCELLED":
                    if row["identity"] and self.connection().execute(
                        """SELECT 1 FROM prints WHERE device=? AND identity=? AND format IS NULL
                           LIMIT 1 OFFSET 1""", (device, row["identity"]),
                    ).fetchone():
                        return None
                    return row

    def record(self, events):
        with self.lock:
            self.pending.extend(events)
            if not self.pending or time.monotonic() < self.retry:
                return
            try:
                with self.connection() as db:
                    for event in self.pending:
                        count = db.total_changes
                        if event.get("state") in ENDED:
                            feed_tracker.save(db, event, False)
                        created = self.apply(db, event)
                        if created and event.get("state") in ACTIVE:
                            self.consume_transfer(db, event)
                        if event.get("state") in ACTIVE:
                            feed_tracker.save(db, event, created)
                        if event.get("state") == "FINISH" and db.total_changes != count:
                            self.stats_dirty = True
                            self.match_revision += 1
                        proof = event.get("proof")
                        if proof and event.get("state") in ACTIVE:
                            db.execute("""INSERT OR IGNORE INTO slice_proofs(print_id,sha,plate,model)
                                SELECT id,?,?,? FROM prints WHERE device=? AND task=? AND open=1
                                AND format IS NULL AND first>=? AND first<=?""",
                                (*proof[:3], event["device"], event["task"], proof[3], proof[3]+120))
                        if event.get("rolls") and event.get("task"):
                            db.executemany("""INSERT OR IGNORE INTO run_rolls
                                SELECT id,?,?,? FROM prints WHERE device=? AND task=? AND open=1 AND format IS NULL""",
                                [(*v, event["device"], event["task"]) for v in event["rolls"]])
                        if "photoJobs" not in event:
                            # The send may precede the first archived layer by minutes.
                            # Keep it through pauses, restarts and lost replies.
                            device = event["device"]
                            if event["state"] in ENDED or event["state"] == "IDLE":
                                db.execute("""DELETE FROM dispatched_files WHERE device=?
                                   AND sent<=? AND CASE WHEN ?='IDLE' THEN sent<=? ELSE task=? END""",
                                           (device, event["seen"], event["state"],
                                            event["seen"] - 120, event["task"]))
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
            # A different positive job ID also matters on terminal packets.
            # Some printers clear their ID on completion, so absence is not a conflict.
            changed = (event["task"] and old["task"] != event["task"]) or (
                old["identity"]
                and event["identity"]
                and old["identity"] != event["identity"]
            )
            if state == "IDLE" or changed:
                db.execute(
                    "UPDATE prints SET open=0,state='UNKNOWN' WHERE id=?", (old["id"],)
                )
                old = None
        if not active and not old:
            if state == "CANCELLED" and "corrects" in event:
                History.correct_cancel(db, event)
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
        if old and state in ("FAILED", "CANCELLED", "CANCELED"):
            # The terminal packet often resets counters to zero.
            for key in ("progress", "layer", "layers"):
                if values[key] == 0 and old[key]:
                    values[key] = old[key]
        if not old:
            db.execute(
                """INSERT INTO prints(device,printer,task,identity,state,first,seen,progress,layer,layers,errors,slice,last_pause)
              VALUES(:device,:printer,:task,:identity,:state,:first,:seen,:progress,:layer,:layers,:errors,:slice,:last_pause)""",
                values,
            )
            return True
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

    @staticmethod
    def correct_cancel(db, event):
        # Only correct a generic failure for the exact transition we saw.
        last = db.execute(
            """SELECT id,state,ended,errors,task,identity FROM prints WHERE device=? AND format IS NULL
               ORDER BY id DESC LIMIT 1""", (event["device"],)
        ).fetchone()
        if (not last or last["state"] != "FAILED" or last["ended"] != event["corrects"]
                or last["task"] != event.get("task") or last["identity"] != event.get("identity")):
            return
        prior = json.loads(last["errors"])
        if FAILED not in prior or any(msg != FAILED and not HMS_MESSAGE.fullmatch(msg) for msg in prior):
            return
        errors = list(dict.fromkeys([msg for msg in prior if msg != FAILED] + event["errors"]))
        db.execute("UPDATE prints SET state='CANCELLED', errors=? WHERE id=?",
                   (json.dumps(errors, ensure_ascii=False), last["id"]))

    def target(self, device, task):
        with self.lock:
            row = self.connection().execute(
                """SELECT id, EXISTS(SELECT 1 FROM print_files WHERE print_id=prints.id)
                   FROM prints WHERE device=? AND task=? AND open=1 AND format IS NULL""",
                (device, task),
            ).fetchone()
            return tuple(row) if row else None

    def current_archive(self, device, data, task, plate, layers):
        # Only the open run is eligible. Some A1 LAN jobs have no task ID,
        # but carry the verified SHA-256 prefix in their transfer filename.
        with self.lock:
            row = self.connection().execute(
                """SELECT p.id,p.identity,p.layers,f.sha FROM prints p
                   JOIN print_files f ON f.print_id=p.id
                   WHERE p.device=? AND p.task=? AND p.open=1 AND p.format IS NULL""",
                (device, task),
            ).fetchone()
        if not row or (layers and row["layers"] and layers != row["layers"]):
            return None
        uid = identifier(data)
        if uid or row["identity"]:
            if uid != row["identity"]:
                return None
        elif not filename(task).lower().endswith("-" + row["sha"][:8] + ".gcode.3mf"):
            return None
        obj = self.archived(row["id"])
        if plate is not None and obj.info["plate"] != plate:
            return None
        return obj

    def attach(self, record, device, obj):
        # Never re-resolve a job by name after a transfer: reprints can have identical names.
        meta = {k: obj.info[k] for k in ("filename", "plate", "grams", "seconds", "size")
                if k in obj.info}
        digest = obj.info["sha256"]
        if obj.upload_info:
            meta["uploadInfo"] = obj.upload_info
        with self.lock, self.connection() as db:
            row = db.execute(
                """SELECT task,slice,layers FROM prints WHERE id=? AND device=? AND format IS NULL""",
                (record, device),
            ).fetchone()
            if not row or (filename(row["task"]) != meta["filename"]
                           and obj.local_match != (row["task"], row["layers"])):
                raise ValueError("Wrong print")
            previous = json.loads(row["slice"] or "{}")
            if "sha256" in previous:
                meta["sha256"] = digest
            if any(meta.get(k) != v for k, v in previous.items() if v is not None):
                raise ValueError("Slice metadata mismatch")
            db.execute("INSERT OR IGNORE INTO slice_files VALUES(?,?)",
                       (digest, obj.buf.getbuffer()))
            db.execute("INSERT INTO print_files VALUES(?,?)", (record, digest))
            self.stats_dirty = True
            self.match_revision += 1
            db.execute("UPDATE prints SET slice=? WHERE id=?", (json.dumps(meta), record))

        if obj.info["paths"]:
            self.previews.append((record, None))

    def warm_next(self):
        # Keep only IDs between ticks. Re-open and verify outside the write transaction.
        if not self.previews or self.paths.build.locked():
            return
        record, device = self.previews.popleft()
        try:
            obj = self.archived(record) if device is None else self.queued_upload(device, record)
            if obj.info["paths"]:
                self.paths.read(obj)
        except (LookupError, QueueConflict):
            pass  # Removed from the queue before its turn.
        except Exception as exc:
            logging.getLogger("uvicorn.error").warning("Preview skipped: %s", type(exc).__name__)

    def reserve_photo(self, physical, sha, media):
        """Fence a standalone IPP call by physical UUID, even across a restart."""
        attempt = secrets.token_hex(16)
        with self.lock, self.connection() as db:
            if db.execute("""INSERT OR IGNORE INTO photo_sends(attempt,physical,sha,media,sent)
                             VALUES (?,?,?,?,?)""", (attempt, physical, sha, media, int(time.time()))).rowcount:
                return attempt
        raise QueueConflict("上一张照片的接收情况尚未确认，请先核对打印机")

    def photo_result(self, attempt, job):
        with self.lock, self.connection() as db:
            # NULL remains unresolved. Zero is only a known pre-submission
            # failure and must never be presented as a printer job ID.
            if job is None or type(job) is int and 0 < job <= 2147483647:
                db.execute("UPDATE photo_sends SET job=? WHERE attempt=? AND job IS NULL", (job or 0, attempt))

    def pending_photo(self, physical):
        with self.lock:
            return [dict(kind="photo", **r) for r in self.connection().execute(
                "SELECT attempt,sha,media,sent FROM photo_sends WHERE physical=? AND job IS NULL", (physical,))]

    @staticmethod
    def legacy_sources(db):
        """Include unresolved direct sends even when no queue row exists."""
        return {r[0] for r in db.execute("""
            SELECT device FROM print_queues UNION SELECT device FROM dispatched_files
            UNION SELECT device FROM reprint_sends WHERE sent>?
            UNION SELECT device FROM prints WHERE open=1""", (time.time() - 120,))}

    @staticmethod
    def unverified_runs(db, device, observations):
        # Watching a job started on the control panel is not an outstanding
        # send. Never infer this from a cached status or a filename alone.
        live = (observations or {}).get(device)
        now = time.time()
        for row in db.execute("""SELECT id,task,state,seen,identity,format,layer,layers
                                 FROM prints WHERE device=? AND open=1""", (device,)):
            if (live and row["format"] is None and row["state"] in ACTIVE and
                    live["state"] == row["state"] and live["task"] == row["task"] and
                    0 <= now - live["seen"] < 45 and 0 <= now - row["seen"] < 105):
                if live["identity"] or row["identity"]:
                    if live["identity"] == row["identity"]:
                        continue
                elif (row["layer"] and row["layers"] and live["layer"] == row["layer"]
                      and live["layers"] == row["layers"]):
                    continue
            yield dict(kind="running", **{k: row[k] for k in ("id", "task", "state", "seen")})

    def studio_source(self, device, *, mapped=None, observations=None):
        """A read-only view of local queue provenance, even after cutover."""
        with self.lock:
            db = self.connection()
            gen = db.execute("SELECT generation FROM studio_generation WHERE singleton=1").fetchone()[0]
            rev, items = self._queue(db, device)
            pending = [dict(kind="review", entry=i["id"]) for i in items if i.get("review")]
            for i in items:
                try:
                    i["sha256"] = self._queue_item(db, device, i)
                except (ValueError, QueueConflict, KeyError):
                    i["sha256"] = None
            pending.extend(dict(kind="sent", **dict(r)) for r in db.execute(
                "SELECT task,sha,sent,entry FROM dispatched_files WHERE device=?", (device,)))
            pending.extend(self.unverified_runs(db, device, observations))
            if db.execute("SELECT 1 FROM reprint_sends WHERE device=? AND sent>?",
                          (device, time.time() - 120)).fetchone():
                pending.append(dict(kind="sending"))
            if mapped is not None:
                # Do not sign an empty inventory for a removed or renamed
                # connection with work still in its original database.
                for unknown in self.legacy_sources(db) - mapped:
                    if (self._queue(db, unknown)[1] or any(self.unverified_runs(db, unknown, observations))
                            or db.execute("""
                        SELECT 1 FROM dispatched_files WHERE device=?
                        UNION ALL SELECT 1 FROM reprint_sends WHERE device=? AND sent>?""",
                        (unknown, unknown, time.time() - 120)).fetchone()):
                        pending.append(dict(kind="unmapped"))
                        break
            return gen, dict(revision=rev, items=items), pending

    def print_queues(self, devices, *, observations=False):
        """A small ordered plan per printer. No slice blobs or launch permissions."""
        if not devices:
            return {}
        names = ",".join("?" for _ in devices)
        with self.lock:
            db = self.connection()
            rows = db.execute(
                f"SELECT * FROM print_queues WHERE device IN ({names})", tuple(devices)
            ).fetchall()
            if observations:
                generation = db.execute("SELECT generation FROM studio_generation WHERE singleton=1").fetchone()[0]
        result = {r["device"]: dict(revision=r["revision"], items=json.loads(r["items"]))
                  for r in rows}
        if observations:
            for device in devices:
                result.setdefault(device, dict(revision=0, items=[]))["generation"] = generation
        if self.studio_tasks:
            for device in devices:
                try:
                    if plan := self.studio_tasks.plan(device):
                        from studio_plans import public_queue
                        result[device] = public_queue(plan)
                except QueueConflict:
                    # During cutover a frozen source still owns evidence. A
                    # monitoring-only replica has no queue of its own.
                    if observations and self.studio_tasks.frozen_source(device):
                        result[device]["frozen"] = True
                    else:
                        result.pop(device, None)
        return result

    @staticmethod
    def _queue(db, device):
        row = db.execute("SELECT revision,items FROM print_queues WHERE device=?", (device,)).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, [])

    @staticmethod
    def _save_queue(db, device, revision, items):
        db.execute("INSERT OR REPLACE INTO print_queues VALUES(?,?,?)",
                   (device, revision + 1, json.dumps(items, ensure_ascii=False)))
        return dict(revision=revision + 1, items=items)

    def queued_upload(self, device, entry):
        if self.studio_tasks and self.studio_tasks.governed(device):
            return self.studio_tasks.read(device, entry)
        return self.legacy_upload(device, entry)

    def legacy_upload(self, device, entry):
        with self.lock:
            row = self.connection().execute(
                """SELECT q.*,s.info FROM queued_uploads q LEFT JOIN queued_file_info s
                   USING(device,entry) WHERE device=? AND entry=?""", (device, entry)
            ).fetchone()
        if not row:
            raise QueueConflict("排队文件已失效，请重新上传")
        obj = Archive(io.BytesIO(row["content"]), row["filename"], row["plate"])
        if obj.info["sha256"] != row["sha"]:
            raise QueueConflict("排队文件校验失败，请移除后重新上传")
        if row["info"]:
            obj.upload_info = json.loads(row["info"])
        return obj

    def _store_upload(self, db, device, entry, upload):
        self.match_revision += 1
        size = db.execute("SELECT coalesce(sum(length(content)),0) FROM queued_uploads").fetchone()[0]
        if size + upload.info["size"] > 256 * 1024**2:
            raise QueueConflict("排队文件已达 256 MiB 上限，请先移除不需要的任务")
        with upload.buf.getbuffer() as content:
            db.execute("INSERT INTO queued_uploads VALUES(?,?,?,?,?,?)",
                       (device, entry, upload.info["filename"], upload.info["plate"],
                        upload.info["sha256"], content))
        if upload.upload_info:
            db.execute("INSERT INTO queued_file_info VALUES(?,?,?)",
                       (device, entry, json.dumps(upload.upload_info)))

    def _release_upload(self, db, device, entry):
        """A user's filing decision outlives a queue entry, never its authority."""
        from file_folders import trashed_files
        row = db.execute("""SELECT q.*, i.info FROM queued_uploads q
                 LEFT JOIN queued_file_info i USING(device,entry)
                 WHERE q.device=? AND q.entry=?
                   AND (EXISTS(SELECT 1 FROM file_placements WHERE sha=q.sha)
                     OR EXISTS(SELECT 1 FROM file_info WHERE sha=q.sha AND name<>''))
                   AND NOT EXISTS(SELECT 1 FROM slice_files WHERE sha=q.sha)""",
                         (device, entry)).fetchone()
        if (row and row["sha"] not in trashed_files(db)
                and hashlib.sha256(row["content"]).hexdigest() == row["sha"]):
            # Preserve only validated content. Never extend a temporary upload
            # or manufacture a historical print, queue id or dispatch ticket.
            info = json.loads(row["info"] or "{}")
            filename = info.get("original") or row["filename"]
            db.execute("INSERT INTO slice_files VALUES(?,?)", (row["sha"], row["content"]))
            db.execute("INSERT INTO model_projects VALUES(?,?,?,?,?)",
                       (row["sha"], filename, "3MF", json.dumps([row["plate"]]), info.get("uploaded") or time.time()))
            db.execute("INSERT INTO library_slices VALUES(?)", (row["sha"],))
            self.match_revision += 1
        db.execute("DELETE FROM queued_uploads WHERE device=? AND entry=?", (device, entry))

    @staticmethod
    def _queue_item(db, device, item, *, content=False):
        # No transfer of actual bytes when reporting queue state to an agent.
        record = item["record"]
        if record is None:
            columns = "sha,plate,content" if content else "sha,plate"
            row = db.execute(f"SELECT {columns} FROM queued_uploads WHERE device=? AND entry=?",
                             (device, item["id"])).fetchone()
        else:
            columns = "f.sha,p.slice,f.content" if content else "a.sha,p.slice"
            table = " JOIN slice_files f ON f.sha=a.sha" if content else ""
            row = db.execute(f"""SELECT {columns} FROM prints p JOIN print_files a ON p.id=a.print_id
                               {table} WHERE p.device=? AND p.id=? AND p.open=0 AND p.format IS NULL""",
                             (device, record)).fetchone()
        if not row:
            return None
        plate = row[1] if record is None else json.loads(row[1])["plate"]
        if plate != item["plate"] or (content and hashlib.sha256(row[2]).hexdigest() != row[0]):
            raise QueueConflict("排队切片或盘号已变化，请核对原件")
        return row[0]

    @classmethod
    def _details(cls, db, device, queue):
        for item in queue["items"]:
            item["sha256"] = cls._queue_item(db, device, item)
        return queue

    def queue_details(self, device):
        if self.studio_tasks and (plan := self.studio_tasks.plan(device)):
            from studio_plans import public_queue
            return public_queue(plan, detail=True)
        with self.lock:
            db = self.connection()
            revision, items = self._queue(db, device)
            return self._details(db, device, dict(revision=revision, items=items))

    @classmethod
    def _editable(cls, db, device, revision):
        current, items = cls._queue(db, device)
        if current != revision:
            raise QueueConflict("队列已更新，请先读取最新队列")
        if any(item.get("review") for item in items):
            raise QueueConflict("队首发送结果待核对，请先到看板处理")
        return items

    def change_queue(self, device, revision, action, *, entry=None, entries=None, expected=None,
                     target=None, target_revision=None, add=None, upload=None, digest=None):
        """Replace in place or move across printers with a single SQLite commit.
        IDs are never reused. A lost response cannot apply the same revision twice.
        """
        with self.lock, self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.studio_tasks:
                self.studio_tasks.legacy(device)
                if target:
                    self.studio_tasks.legacy(target)
            items = self._editable(db, device, revision)
            out = dict(device=device, status=action)
            if action == "reordered":
                by_id = {item["id"]: item for item in items}
                if not entries or len(entries) != len(items) or set(by_id) != set(entries):
                    raise QueueConflict("请按新顺序提交全部队列项 ID，每项恰好一次")
                items = [by_id[k] for k in entries]
            else:
                index = next((i for i, item in enumerate(items) if item["id"] == entry), None)
                if index is None:
                    raise QueueConflict("找不到指定队列项")
                previous = items.pop(index)
                out["entry"] = entry
                if action in ("replaced", "moved"):
                    sha = self._queue_item(db, device, previous, content=True)
                    if not sha or (sha, previous["plate"]) != expected:
                        raise QueueConflict("源任务的切片或盘号不符")
                    if action == "moved":
                        if target == device or (digest, add["plate"]) != expected:
                            raise QueueConflict("目标设备或切片不正确")
                        dest = self._editable(db, target, target_revision)
                        if len(dest) >= 100:
                            raise QueueConflict("目标队列已满")
                        pos = len(dest)
                    else:
                        target, target_revision, dest, pos = device, revision, items, index
                    new = dict(id=target_revision + 1, **add)
                    dest.insert(pos, new)
                    out.update(newEntry=new["id"], position=pos+1, sha256=digest, plate=new["plate"])
                elif action != "removed":
                    raise QueueConflict("未知队列操作")
                # Space is reclaimed inside the same transaction. Even an I/O
                # error on the last write restores the original and its metadata.
                self._release_upload(db, device, entry)
                if action in ("replaced", "moved"):
                    if upload is not None:
                        self._store_upload(db, target, new["id"], upload)
                    if not digest or self._queue_item(db, target, new, content=True) != digest:
                        raise QueueConflict("写入后的切片哈希或盘号不符")
                    if action == "moved":
                        result = self._save_queue(db, target, target_revision, dest)
                        out.update(targetDevice=target, targetQueue=self._details(db, target, result))
            queue = self._save_queue(db, device, revision, items)
            out["queue"] = self._details(db, device, queue)
        if upload is not None and upload.info["paths"]:
            self.previews.append((new["id"], target))
        return out

    def edit_queue(self, device, revision, *, add=None, entry=None, position=None, upload=None):
        with self.lock, self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current, items = self._queue(db, device)
            if self.studio_tasks:
                self.studio_tasks.legacy(device)
            if current != revision:
                raise QueueConflict("队列已更新，请核对后重试")
            if add is not None:
                if len(items) >= 100:
                    raise QueueConflict("每台打印机最多可排 100 项任务")
                if upload is not None:
                    self._store_upload(db, device, current + 1, upload)
                elif not self._queue_item(db, device, add):
                    raise QueueConflict("原归档已删除，请刷新后重试")
                items.append(dict(id=current + 1, **add))
            else:
                i = next((i for i, item in enumerate(items) if item["id"] == entry), None)
                if i is None or (position is not None and not 0 <= position < len(items)):
                    raise QueueConflict("队列位置已变化，请核对后重试")
                item = items.pop(i)
                if position is not None:
                    items.insert(position, item)
                else:
                    self._release_upload(db, device, entry)
            result = self._save_queue(db, device, current, items)
        if add is not None and upload is not None and upload.info["paths"]:
            self.previews.append((current + 1, device))
        return result

    @staticmethod
    def _require_first(items, entry, record):
        if (not items or items[0]["id"] != entry or items[0]["record"] != record
                or items[0].get("review")):
            raise QueueConflict("队首任务已变化或需核对，请查看打印队列")

    def check_first(self, device, entry, record):
        if self.studio_tasks and (plan := self.studio_tasks.plan(device)):
            from studio_plans import public_queue
            self._require_first(public_queue(plan)["items"], entry, record)
            return
        with self.lock:
            _, items = self._queue(self.connection(), device)
            self._require_first(items, entry, record)

    def resolve_reprint(self, device, entry, status):
        if self.studio_tasks:
            self.studio_tasks.legacy(device)
        with self.lock, self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            revision, items = self._queue(db, device)
            # A lost reply or restart must never turn a possible send into another start.
            if status == "uncertain" or not items or items[0]["id"] != entry:
                return dict(revision=revision, items=items)
            if status in ("accepted", "started"):
                items.pop(0)
                self._release_upload(db, device, entry)
            else:
                items[0].pop("review", None)
            return self._save_queue(db, device, revision, items)

    def valid_ticket_source(self, device, ticket):
        if self.studio_tasks and ticket.entry is not None and (plan := self.studio_tasks.plan(device)):
            return bool(plan["items"] and plan["items"][0]["id"] == ticket.entry
                        and plan["items"][0]["file"]["sha"] == ticket.digest and not plan["active"])
        if self.studio_tasks and ticket.record and ticket.record >= 1 << 48:
            try:
                return self.archived(ticket.record, device=device).info["sha256"] == ticket.digest
            except (LookupError, ValueError):
                return False
        # A purge may have won the write lock while the slicer was reading.
        with self.lock:
            db = self.connection()
            if ticket.entry is not None:
                _, items = self._queue(db, device)
                if not items or items[0]["id"] != ticket.entry:
                    return False
            if ticket.record is None and ticket.entry is None:
                return True
            return self._queue_item(db, device, dict(id=ticket.entry, record=ticket.record,
                                                     plate=ticket.plate)) == ticket.digest

    def remember_transfer(self, device, task, proof, choice):
        """Bridge the interval between a verified, published copy and the first sample.

        A reservation, filename, or a queue entry on its own is not a receipt.
        This local, short-lived table is deliberately excluded from recovery.
        """
        digest, plate, model, sent = proof
        if (not re.fullmatch("[0-9a-f]{64}", digest)
                or not re.search("-R[0-9a-f]{12}-" + digest[:8] + "$", task)
                or type(plate) is not int or plate <= 0 or not model):
            return False
        with self.lock, self.connection() as db:
            return db.execute("""INSERT OR IGNORE INTO readback_receipts
                SELECT device,task,sha,?,?,?,? FROM dispatched_files
                WHERE device=? AND task=? AND sha=? AND ? BETWEEN sent AND sent+120
                AND NOT EXISTS (SELECT 1 FROM prints WHERE device=? AND task IN (?,?)
                                AND first>=? AND format IS NULL)""",
                (plate, model, sent, json.dumps(choice) if choice else None,
                 device, task, digest, sent, device, task, task+".gcode.3mf", sent)).rowcount == 1

    @staticmethod
    def consume_transfer(db, event):
        saved = db.execute("""SELECT task,sha,plate,model,sent,selection FROM readback_receipts
                              WHERE device=?""", (event["device"],)).fetchone()
        if not saved or event["first"] < saved["sent"]:
            return
        # The first new run on that device consumes the opportunity even when
        # its name differs. A second run must never inherit the same receipt.
        db.execute("DELETE FROM readback_receipts WHERE device=?", (event["device"],))
        if (event["first"] > saved["sent"] + 120
                or event["task"] not in (saved["task"], saved["task"] + ".gcode.3mf")):
            return
        event.setdefault("proof", (saved["sha"], saved["plate"], saved["model"], saved["sent"]))
        if saved["selection"]:
            event.setdefault("selection", json.loads(saved["selection"]))

    def reject_dispatch(self, device, digest):
        with self.lock, self.connection() as db:
            db.execute("DELETE FROM dispatched_files WHERE device=? AND sha=?", (device, digest))

    def reserve_reprint(self, device, entry=None, record=None, *, digest=None, task=None):
        if self.studio_tasks:
            self.studio_tasks.legacy(device)
        return self.note_send(device, entry, record, digest=digest, task=task)

    def note_send(self, device, entry=None, record=None, *, digest=None, task=None):
        """One process-independent hold per machine, including uncertain sends."""
        now = time.time()
        with self.lock, self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if entry is not None:
                revision, items = self._queue(db, device)
                self._require_first(items, entry, record)
            reserved = db.execute(
                """INSERT INTO reprint_sends(device,sent) VALUES(?,?)
                   ON CONFLICT(device) DO UPDATE SET sent=excluded.sent
                   WHERE reprint_sends.sent<=?""", (device, now, now - 120),
            ).rowcount == 1
            if reserved:
                db.execute("DELETE FROM readback_receipts WHERE device=?", (device,))
            if reserved and digest:
                db.execute("INSERT OR REPLACE INTO dispatched_files VALUES(?,?,?,?,?)",
                           (device, digest, task, entry, now))
            if reserved and entry is not None:
                items[0]["review"] = True
                self._save_queue(db, device, revision, items)
            return reserved

    def reprint_pending(self, device):
        if self.studio_tasks and self.studio_tasks.governed(device):
            try:
                plan = self.studio_tasks.plan(device)
                if plan["active"] or time.time() < plan.get("holdUntil", 0):
                    return True
            except QueueConflict:
                return True
        with self.lock:
            return self.connection().execute(
                "SELECT 1 FROM reprint_sends WHERE device=? AND sent>?",
                (device, time.time() - 120),
            ).fetchone() is not None

    def archived(self, record, *, device=None):
        if device and self.studio_tasks and record >= 1 << 48:
            return self.studio_tasks.c.catalog.archive(record, device)
        with self.lock:
            row = self.connection().execute(
                """SELECT p.slice,f.sha,f.content FROM prints p
                   JOIN print_files a ON p.id=a.print_id JOIN slice_files f ON f.sha=a.sha
                   WHERE p.id=? AND p.format IS NULL
                     AND (? IS NULL OR (p.device=? AND p.open=0))""",
                (record, device, device),
            ).fetchone()
        if not row:
            raise LookupError
        meta = json.loads(row["slice"])
        obj = Archive(io.BytesIO(row["content"]), meta["filename"], meta["plate"])
        if obj.info["sha256"] != row["sha"]:
            raise ValueError("Corrupt archive")
        return obj

    def save_project(self, data, info, parent=0):
        from file_folders import _roots, _place
        from fastapi import HTTPException
        sha = info["sha256"]
        with self.lock, self.connection() as db:
            if self.error:
                raise sqlite3.OperationalError
            folders = {r["id"]: r for r in db.execute("SELECT * FROM file_folders")}
            trashed, hidden = _roots(db, folders)
            if parent and (parent not in folders or parent in hidden):
                raise HTTPException(409, "目标文件夹已不存在，请刷新后重试")
            if sha in trashed:
                raise QueueConflict
            db.execute("INSERT OR IGNORE INTO slice_files VALUES (?,?)", (sha, data))
            added = db.execute("INSERT OR IGNORE INTO model_projects VALUES (?,?,?,?,?)",
                               (sha, info["filename"], info["model"], json.dumps(info["plates"]), time.time()))
            if added.rowcount:
                if not info.get("project", True) and not info.get("attachment"):
                    db.execute("INSERT INTO library_slices VALUES (?)", (sha,))
                if parent and not db.execute("SELECT 1 FROM file_placements WHERE sha=?", (sha,)).fetchone():
                    _place(db, [sha], parent)
                    db.execute("UPDATE folder_revision SET revision=revision+1 WHERE id=1")
                self.match_revision += 1
            return bool(added.rowcount)

    def original(self, sha):
        """Existing archive/queue bytes take precedence over disposable remote copies."""
        with self.lock:
            row = self.connection().execute(
                """SELECT content FROM slice_files WHERE sha=?
                   UNION ALL SELECT content FROM queued_uploads WHERE sha=? LIMIT 1""",
                (sha, sha),
            ).fetchone()
        if row and hashlib.sha256(row["content"]).hexdigest() == sha:
            return row["content"]

    def job_timeline(self, device, task, obj):
        info = self.preview_info(obj)
        raw = info.get("slice", {}).get("filaments") or info.get("filaments", [])
        with self.lock, self.connection() as db:
            row = db.execute("""SELECT p.first,r.selection FROM prints p
                LEFT JOIN run_supply r ON p.id=r.print_id
                WHERE p.device=? AND p.task=? AND p.open=1 AND p.format IS NULL""",
                (device, task)).fetchone()
        selection = json.loads(row[1]) if row and row[1] else {}
        slots = {}
        if selection.get("sha") == info["sha256"] and selection.get("plate") == info["plate"]:
            slots = {s["filament"]: s["slot"] for s in selection["items"]}
        colors = [dict(id=f["id"], slot=slots.get(f["id"]), type=f.get("type"),
                       colorName=f.get("colorName"), color=(f.get("color") or "").lstrip("#")[:6])
                  for f in raw if f.get("id")]
        return dict(start=row[0] if row else None, filaments=colors,
                    preview=info)

    def preview_info(self, obj):
        """Only the verified plate being previewed, sharing the file library's summaries."""
        info = obj.info
        if not 0 < info["size"] <= LIMIT:
            return info
        sha, plate = info["sha256"], info["plate"]
        with self.spec_lock:
            specs = self.slice_specs.setdefault(sha, {})
            if plate not in specs:
                specs[plate] = read_slices(obj.buf.getvalue(), [plate]).get(plate, {})
            spec = specs[plate]
        return info | {"slice": spec} if spec else info

    def _describe_files(self, files):
        # Read each immutable source once on the first visit. Keep only small,
        # per-plate summaries. Never hold the history lock while opening a ZIP.
        with self.spec_lock:
            cached = {}
            for sha, item in files.items():
                if item.get("project") or item.get("attachment"):
                    continue
                plates = {u["plate"] for u in item["uses"] if u["kind"] != "staged"}
                if not plates or not 0 < item["size"] <= LIMIT:
                    continue
                specs = self.slice_specs.get(sha, {})
                missing = plates.difference(specs)
                if missing:
                    content = self.original(sha)
                    if content is None:
                        continue
                    fresh = read_slices(content, missing)
                    del content
                    specs = {**specs, **{n: fresh.get(n, {}) for n in missing}}
                cached[sha] = {n: specs[n] for n in plates}
                item.setdefault("slices", {}).update(cached[sha])
            self.slice_specs = cached

    def files(self, device_names, staged=(), *, retained=False, describe=True):
        """Index only backed print files. Keep BLOBs and credentials out of the listing."""
        with self.lock:
            db = self.connection()
            archives = db.execute("""
                SELECT p.id,p.device,p.printer,p.task,p.first,p.slice,p.open,f.sha,length(f.content) size
                FROM print_files a JOIN prints p ON p.id=a.print_id
                JOIN slice_files f ON f.sha=a.sha
                WHERE p.format IS NULL ORDER BY p.id DESC""").fetchall()
            queued = db.execute("""
                SELECT q.device,q.entry,q.filename,q.plate,q.sha,length(q.content) size,s.info
                FROM queued_uploads q LEFT JOIN queued_file_info s USING(device,entry)""").fetchall()
            plans = db.execute("SELECT device,items FROM print_queues").fetchall()
            projects = db.execute("""SELECT m.*,length(f.content) size, EXISTS(SELECT 1 FROM library_slices s WHERE s.sha=m.sha) sliced FROM model_projects m
                                     JOIN slice_files f USING(sha)""").fetchall() if retained else ()
            saved = db.execute("""SELECT r.*,length(f.content) size FROM recycled_files r
                                  JOIN slice_files f USING(sha) WHERE r.filename IS NOT NULL""").fetchall() if retained else ()

        files, records = {}, {}

        def add(sha, size, ref):
            item = files.setdefault(sha, dict(sha256=sha, size=size, uses=[]))
            item["uses"].append(ref)

        for row in archives:
            meta = json.loads(row["slice"])
            ref = dict(kind="archive", record=row["id"], device=row["device"],
                       printer=row["printer"], task=row["task"], at=row["first"],
                       filename=meta["filename"], plate=meta["plate"], open=bool(row["open"]),
                       **meta.get("uploadInfo", {}))
            add(row["sha"], row["size"], ref)
            records[row["id"]] = (row["sha"], row["size"], ref)

        # Historical reprints reference an existing archive. Uploaded queue items
        # own their data only until removed/accepted. Never match by task name.
        uploads = {(row["device"], row["entry"]): row for row in queued}
        for plan in plans:
            device = plan["device"]
            for pos, item in enumerate(json.loads(plan["items"]), 1):
                record = item["record"]
                ref = dict(kind="queue", device=device, record=record, task=item["task"],
                           entry=item["id"], plate=item["plate"], position=pos)
                if record is not None:
                    stored = records.get(record)
                    if not stored or stored[2]["device"] != device:
                        continue
                    sha, size, old = stored
                    ref.update(filename=old["filename"], at=old["at"])
                else:
                    row = uploads.get((device, item["id"]))
                    if not row:
                        continue
                    sha, size = row["sha"], row["size"]
                    info = json.loads(row["info"] or "{}")
                    ref.update(filename=row["filename"], at=info.get("uploaded"), **info)
                ref["printer"] = device_names.get(device, device)
                add(sha, size, ref)

        for row in projects:
            sha = row["sha"]
            # An empty plate list denotes an opaque library attachment.
            if row["plates"] == "[]":
                add(sha, row["size"], dict(kind="cached", device="attachment", source="web",
                    printer=row["model"], filename=row["filename"], plate=1, at=row["stamp"]))
                files[sha].update(attachment=True, cachedOriginal=True)
                continue
            for n in json.loads(row["plates"]):
                add(sha, row["size"], dict(kind="cached", device="project", source="web",
                    printer=row["model"] or "STL", filename=row["filename"], plate=n, at=row["stamp"]))
            files[sha]["cachedOriginal"] = True
            if not row["sliced"]:
                files[sha].update(project=True, mesh={str(n): True for n in json.loads(row["plates"])})
        for row in saved:
            if row["sha"] not in files:
                add(row["sha"], row["size"], dict(kind="cached", device=row["device"],
                    printer=device_names.get(row["device"], row["device"]), plate=row["plate"],
                    filename=row["filename"], at=row["stamp"]))
                files[row["sha"]]["cachedOriginal"] = True
        for doc in staged:
            add(doc["sha256"], doc["size"], dict(
                kind="staged", downloadable=True, device=doc["device"], printer=doc["printer"],
                filename=doc["filename"], original=doc["original"], source=doc["source"],
                at=doc["uploaded"], expires=doc["expires"], plates=doc["plates"],
                **({"expiresIn": doc["expiresIn"]} if "expiresIn" in doc else {}),
            ))
            files[doc["sha256"]].setdefault("slices", {}).update(doc.get("slices") or {})
        if describe:
            self._describe_files(files)
        for item in files.values():
            item["uses"].sort(key=lambda ref: ref["at"] or 0, reverse=True)
        return sorted(files.values(), key=lambda item: item["uses"][0]["at"] or 0, reverse=True)

    def timeline(self, devices, since, limit=500):
        """Small overview projection. Include long runs even after many short jobs."""
        if not devices:
            return dict(items=[], more=False, error=self.error)
        names = ",".join("?" for _ in devices)
        with self.lock:
            rows = self.connection().execute(
                f"""SELECT id,device,task,state,first,seen,ended,open,errors,format
                    FROM prints WHERE device IN ({names})
                    AND (open=1 OR coalesce(ended,seen)>=?)
                    AND state NOT IN ('QUEUED','HELD')
                    ORDER BY open DESC,coalesce(ended,seen) DESC,id DESC LIMIT ?""",
                (*devices, since, limit + 1),
            ).fetchall()
        items = []
        for row in rows[:limit]:
            item = dict(row)
            item["open"] = bool(item["open"])
            if item.pop("format") is None:
                # Apply the same calibration and older cancellation labels as history.
                decoded = dict(task=item["task"], state=item["state"],
                               errors=json.loads(item["errors"] or "[]"))
                decode_history(decoded)
                item["state"] = decoded["state"]
                if decoded.get("calibration"):
                    item["calibration"] = True
            item.pop("errors")
            items.append(item)
        return dict(items=items, more=len(rows) > limit, error=self.error)

    def page(self, online, device="", query="", before=0, limit=20, *, prefixes=None, record=None):
        with self.lock:
            db = self.connection()
            select = """SELECT *,EXISTS(SELECT 1 FROM print_files WHERE print_id=prints.id)
                        AS archived FROM prints WHERE """
            if record is not None:
                result = db.execute(select + "id=?", (record,)).fetchall()
            else:
                result = db.execute(
                    select + """(?='' OR device=?) AND (?=0 OR id<?)
                    AND instr(lower(task || ' ' || printer),lower(?))>0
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
                    decode_history(item, (prefixes or {}).get(item["device"], ""))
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
                    for k in ("filename", "plate", "grams", "seconds", "size", "sha256")
                    if k in info
                }
                if getattr(p.job.archive, "upload_info", None):
                    rows[-1]["slice"]["uploadInfo"] = p.job.archive.upload_info
            # A successful readback and an observed, *unique* transfer id
            # bind the full digest to exactly one run. Do not consume an
            # ordinary filename, an idle packet, or a command echo as proof.
            receipt = getattr(p, "dispatch", None)
            if isinstance(receipt, dict) and receipt.get("proof") and receipt["status"] != "rejected":
                task, proof = receipt["proof"]
                for row in rows:
                    if (row["state"] in ACTIVE and row["task"] in (task, task + ".gcode.3mf")
                            and proof[3] <= row["first"] <= proof[3] + 120):
                        row["proof"] = proof
                        receipt.pop("proof")
                        break
            if isinstance(receipt, dict) and receipt.get("selected") and receipt["status"] != "rejected":
                task, stamp, choice = receipt["selected"]
                for row in rows:
                    if (row["state"] in ACTIVE and row["task"] in (task, task + ".gcode.3mf")
                            and stamp <= row["first"] <= stamp + 120):
                        row["selection"] = choice
                        receipt.pop("selected")
                        break
            batch.extend(rows)
    return sorted(batch, key=lambda r: r["first"])
