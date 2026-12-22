"""Virtual folders and reference-checked local 3MF retention."""
import hashlib
import json
from collections import Counter
import re
import time
import unicodedata

from fastapi import HTTPException
from print_history import QueueConflict

MAX_FOLDERS = 256
MAX_DEPTH = 12


def _paths(folders):
    # Folder IDs are host-local. Share only a digest of the absolute virtual path.
    paths = {}
    for fid in folders:
        names = []
        current = fid
        while current:
            if current not in folders or len(names) >= MAX_DEPTH:
                raise ValueError("Invalid folder tree")
            names.append(folders[current]["name"])
            current = folders[current]["parent"]
        paths[fid] = "d:" + hashlib.sha256(json.dumps(names[::-1]).encode()).hexdigest()
    return paths


def pin_catalog(history):
    with history.lock:
        return list(map(list, history.connection().execute("SELECT key,stamp,pinned FROM studio_pins")))


def _merge(db, rows):
    before = db.total_changes
    db.executemany("""INSERT INTO studio_pins VALUES(?,?,?)
        ON CONFLICT(key) DO UPDATE SET stamp=excluded.stamp,pinned=excluded.pinned
        WHERE (excluded.stamp,excluded.pinned) > (studio_pins.stamp,studio_pins.pinned)""", rows)
    return db.total_changes != before


def merge_pins(history, rows):
    # Keep unpins as tombstones so an offline peer cannot restore stale pins.
    limit = time.time_ns() // 1000 + 300_000_000
    if not isinstance(rows, list) or not rows or len(rows) > 65536 or not all(
            isinstance(r, list) and len(r) == 3 and isinstance(r[0], str)
            and re.fullmatch(r"(?:d:)?[0-9a-f]{64}", r[0])
            and type(r[1]) is int and 0 < r[1] <= limit
            and type(r[2]) is int and r[2] in (0, 1) for r in rows):
        return
    with history.lock, history.connection() as db:
        if _merge(db, rows):
            db.execute("UPDATE folder_revision SET revision=revision+1 WHERE id=1")


def _pin(db, keys, enabled):
    latest = db.execute("SELECT coalesce(max(stamp),0) FROM studio_pins").fetchone()[0]
    stamp = max(time.time_ns() // 1000, latest + 1)
    _merge(db, ((key, stamp, int(enabled)) for key in keys))


def _follow_folders(db, previous):
    current = _paths({r["id"]: r for r in db.execute("SELECT * FROM file_folders")})
    if current == previous:
        return
    pins = {r[0] for r in db.execute("SELECT key FROM studio_pins WHERE pinned=1")}
    moved = [f for f, path in previous.items() if path in pins and current.get(f) != path]
    if moved:
        _pin(db, [previous[f] for f in moved], False)
        _pin(db, [current[f] for f in moved if f in current], True)


def _snapshot(db):
    state = {
        "revision": db.execute("SELECT revision FROM folder_revision WHERE id=1").fetchone()[0],
        "folders": [dict(row) for row in db.execute("SELECT id,parent,name FROM file_folders ORDER BY id")],
        "placements": dict(db.execute("SELECT sha,folder FROM file_placements")),
    }
    paths = _paths({f["id"]: f for f in state["folders"]})
    pinned = {r[0] for r in db.execute("SELECT key FROM studio_pins WHERE pinned=1")}
    pins = sorted(k for k in pinned if not k.startswith("d:"))
    pins.extend(f"folder-{fid}" for fid, path in paths.items() if path in pinned)
    if pins:
        state["pins"] = pins
    names, trash = {}, {}
    for key, name, stamp in db.execute("SELECT sha,name,trashed FROM file_info"):
        if name:
            names[key] = name
        if stamp:
            trash[key] = stamp
    if names:
        state["names"] = names
    if trash:
        state["trash"] = trash
    hidden = dict(db.execute("SELECT id,trashed FROM hidden_folders"))
    if hidden:
        state["hidden"] = hidden
    return state


def read(history, *, references=False):
    with history.lock:
        db = history.connection()
        state = _snapshot(db)
        if references:
            try:
                state["references"] = _references(history, db)
                if state["references"] and ("trash" in state or "hidden" in state):
                    folders = {f["id"]: f for f in state["folders"]}
                    files, _ = _roots(db, folders)
                    stamps = {**state.get("trash", {}), **state.get("hidden", {})}
                    cutoff = time.time() - RETENTION
                    state["deferred"] = sum(stamps[files[key]] <= cutoff
                                            for key in state["references"] if key in files)
            except (ValueError, KeyError, TypeError):
                state["referenceError"] = True
        return state


def _name(value, maximum=64):
    if not isinstance(value, str):
        raise HTTPException(400, "请填写文件夹名称")
    value = unicodedata.normalize("NFC", value.strip())
    if (not 1 <= len(value) <= maximum or not value.isprintable() or value in (".", "..")
            or "/" in value or "\\" in value):
        raise HTTPException(400, f"请使用 1 至 {maximum} 个字符，名称不能包含斜杠或控制字符")
    return value


def _validate_tree(folders):
    names = set()
    for item in folders.values():
        key = (item["parent"], item["name"].casefold())
        if key in names:
            raise HTTPException(400, "该位置已有同名文件夹")
        names.add(key)
        seen = set()
        current = item["id"]
        while current:
            if current in seen:
                raise HTTPException(400, "不能移入自身或下级文件夹")
            seen.add(current)
            if len(seen) > MAX_DEPTH:
                raise HTTPException(400, f"最多支持 {MAX_DEPTH} 层文件夹")
            current = folders[current]["parent"]


def _keys(files):
    return isinstance(files, list) and all(isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha)
                                           for sha in files)


def _place(db, files, parent):
    if parent:
        db.executemany("INSERT OR REPLACE INTO file_placements(sha,folder) VALUES(?,?)",
                       ((sha, parent) for sha in files))
    else:
        db.executemany("DELETE FROM file_placements WHERE sha=?", ((sha,) for sha in files))


def _bulk(db, action, data, folders, hidden, parent):
    files, directories = data["files"], data.get("folders", [])
    if (not _keys(files) or not isinstance(directories, list)
            or not 1 <= len(files) + len(directories) <= 512
            or not all(type(f) is int and f in folders for f in directories)):
        raise HTTPException(400, "请一次选择 1 至 512 项")
    files, directories = set(files), set(directories)
    trashed = {r[0] for r in db.execute("SELECT sha FROM file_info WHERE trashed>0")}
    placements = dict(db.execute("SELECT sha,folder FROM file_placements"))

    def ancestors(folder):
        seen = set()
        while folder:
            if folder in seen or folder not in folders:
                raise HTTPException(409, "文件夹路径已变化，请刷新")
            seen.add(folder)
            yield folder
            folder = folders[folder]["parent"]

    if action == "restore":
        if files - trashed or directories - hidden:
            raise HTTPException(409, "回收站已变化，请刷新")
        # Restore to the original parent unless it is still in the trash.
        remaining = hidden - directories
        for folder in directories:
            if remaining.intersection(ancestors(folders[folder]["parent"])):
                folders[folder]["parent"] = 0
        _validate_tree(folders)
        db.executemany("UPDATE file_folders SET parent=? WHERE id=?",
                       ((folders[f]["parent"], f) for f in directories))
        db.executemany("DELETE FROM hidden_folders WHERE id=?", ((f,) for f in directories))
        _place(db, [s for s in files if remaining.intersection(ancestors(placements.get(s)))], 0)
        db.executemany("UPDATE file_info SET trashed=0 WHERE sha=?", ((s,) for s in files))
        db.execute("DELETE FROM file_info WHERE name='' AND trashed=0")
        return
    if files & trashed or any(hidden.intersection(ancestors(f)) for f in
                              [*directories, parent, *(placements.get(s) for s in files)]):
        raise HTTPException(409, "请先从回收站恢复")
    if action in ("pin", "unpin"):
        paths = _paths(folders)
        _pin(db, [*files, *(paths[f] for f in directories)], action == "pin")
        return
    # A selected parent carries all descendants. Never flatten a selected subtree.
    files = [s for s in files if not directories.intersection(ancestors(placements.get(s)))]
    directories = [f for f in directories if not directories.intersection(ancestors(folders[f]["parent"]))]
    if action == "trash":
        stamp = int(time.time())
        db.executemany("INSERT INTO hidden_folders VALUES(?,?)", ((f, stamp) for f in directories))
        db.executemany("INSERT INTO file_info(sha,trashed) VALUES(?,?) "
                       "ON CONFLICT(sha) DO UPDATE SET trashed=excluded.trashed", ((s, stamp) for s in files))
    else:
        for f in directories:
            folders[f]["parent"] = parent
        _validate_tree(folders)
        db.executemany("UPDATE file_folders SET parent=? WHERE id=?", ((parent, f) for f in directories))
        _place(db, files, parent)



RETENTION = 30 * 86400


def _references(history, db):
    """Count tasks, not files, queue snapshots or confirmation dialogs."""
    refs = {}

    def mark(sha, key, phase):
        if sha:
            refs.setdefault(sha, {})[key] = phase

    queued = {}
    for device, items in db.execute("SELECT device,items FROM print_queues"):
        for item in json.loads(items):
            try:
                sha = history._queue_item(db, device, item)
            except QueueConflict as exc:
                raise ValueError("Queue changed") from exc
            if not sha:
                raise ValueError("Missing queue reference")
            key = (device, item["id"])
            queued[key] = sha
            mark(sha, key, "queue")
    for device, entry, sha in db.execute("SELECT device,entry,sha FROM queued_uploads"):
        mark(sha, (device, entry), "queue")

    def pending(device, sha, entry, key):
        if entry is None or queued.get((device, entry)) != sha:
            mark(sha, key, "pending")

    service = history.launches
    if service:
        now = time.monotonic()
        for ticket in service.tickets.copy().values():
            if ticket.expires > now and ticket.entry is None:
                device = ticket.printer.info["id"]
                pending(device, ticket.digest, None, ("ticket", device, ticket.upload, ticket.record, ticket.plate))
        for device, ticket in service.dispatching.copy().items():
            pending(device, ticket.digest, ticket.entry, ("send", device))
    for device, sha, entry, running in db.execute("""SELECT d.device,d.sha,d.entry,
            EXISTS(SELECT 1 FROM prints p WHERE p.device=d.device AND p.task=d.task AND p.open=1)
            FROM dispatched_files d"""):
        if running:
            refs.get(sha, {}).pop((device, entry), None)
            mark(sha, ("send", device), "printing")
        else:
            pending(device, sha, entry, ("send", device))
    for device, sha in db.execute("""SELECT p.device,f.sha FROM prints p
            JOIN print_files f ON p.id=f.print_id WHERE p.open=1 AND p.format IS NULL"""):
        mark(sha, ("send", device), "printing")
    return {sha: dict(Counter(tasks.values())) for sha, tasks in refs.items()}


def trashed_files(db):
    if not db.execute("SELECT 1 FROM hidden_folders LIMIT 1").fetchone():
        return {sha for sha, in db.execute("SELECT sha FROM file_info WHERE trashed>0")}
    folders = {r["id"]: r for r in db.execute("SELECT id,parent FROM file_folders")}
    return set(_roots(db, folders)[0])


def filed_slices(history, requested=None):
    """Only explicitly filed, owned slices. No queue, archive, project or cache proxy."""
    with history.lock:
        db = history.connection()
        hidden = trashed_files(db)
        sql = """SELECT m.sha, m.filename, length(s.content) FROM file_placements
                 JOIN model_projects m USING(sha) JOIN library_slices USING(sha)
                 JOIN slice_files s USING(sha)"""
        if requested is not None:
            sql += " WHERE m.sha=?"
        return [[k, name, size] for k,name,size in db.execute(
            sql, (requested,) if requested is not None else ()) if k not in hidden]


def missing_originals(history):
    with history.lock:
        db = history.connection()
        keys = {k for k, in db.execute("""SELECT sha FROM file_placements
                EXCEPT SELECT sha FROM slice_files EXCEPT SELECT sha FROM queued_uploads""")}
        return keys - trashed_files(db)


def _roots(db, folders):
    """Each independently trashed child keeps its own retention clock."""
    stamps = dict(db.execute("SELECT id,trashed FROM hidden_folders"))
    roots = {}
    for f in folders:
        seen = set()
        parent = f
        while parent:
            if parent not in folders or parent in seen:
                raise ValueError("Invalid folder tree")
            seen.add(parent)
            if parent in stamps:
                roots[f] = parent
                break
            parent = folders[parent]["parent"]
    files = {sha: sha for sha, in db.execute("SELECT sha FROM file_info WHERE trashed>0")}
    for sha, folder in db.execute("SELECT sha,folder FROM file_placements"):
        if folder in roots:
            files.setdefault(sha, roots[folder])
    return files, roots


def _retain(db, keys, stamp):
    # Queue-only uploads otherwise vanish as soon as the last item is removed.
    # Pin one local copy per SHA, never promote remote or staged files.
    last = db.execute("SELECT coalesce(max(id),0) FROM prints").fetchone()[0]
    for sha in keys:
        q = db.execute("""SELECT device,filename,plate FROM queued_uploads WHERE sha=? LIMIT 1""",
                       (sha,)).fetchone()
        if q:
            db.execute("""INSERT OR IGNORE INTO slice_files
                       SELECT sha,content FROM queued_uploads WHERE sha=? LIMIT 1""", (sha,))
        db.execute("""INSERT INTO recycled_files VALUES(?,?,?,?,?,?)
                    ON CONFLICT(sha) DO UPDATE SET last_print=excluded.last_print, stamp=excluded.stamp""",
                   (sha, last, *(q or (None, None, None)), stamp))


def _purge(history, db, folders, selected=None, cutoff=None):
    if history.error or history.pending:
        raise HTTPException(503, "打印历史尚未同步，暂不能清理")
    files, roots = _roots(db, folders)
    stamps = dict(db.execute("SELECT id,trashed FROM hidden_folders"))
    stamps.update(db.execute("SELECT sha,trashed FROM file_info WHERE trashed>0"))
    if selected is None:
        selected = {key for key, stamp in stamps.items() if cutoff is None or stamp <= cutoff}
    if not selected <= stamps.keys() or 0 in selected:
        raise HTTPException(409, "回收站已变化，请刷新")
    refs = _references(history, db)
    keys = {sha for sha, root in files.items() if root in selected}
    blocked = {sha: refs[sha] for sha in keys if sha in refs}
    # A folder is a single restore unit. Don't partially empty protected folders.
    keep = {files[sha] for sha in blocked}
    # Older releases only hid entries. Never expire these archives implicitly.
    scopes = dict(db.execute("SELECT sha,last_print FROM recycled_files"))
    if cutoff is not None:
        keep.update(files[sha] for sha in keys - scopes.keys())
    retained = (set(stamps).intersection(folders) - selected) | keep.intersection(folders)
    retained.update(folder for sha, folder in db.execute("SELECT sha,folder FROM file_placements")
                    if files.get(sha) == sha and (sha not in selected or sha in keep))
    for f in retained:
        while f:
            if f in selected:
                keep.add(f)
            f = folders[f]["parent"]
    targets = selected - keep
    purged = 0
    for sha in keys:
        if files[sha] not in targets:
            continue
        # Preserve links created after trashing. Clear only archived model data;
        # task rows, queue BLOBs, external caches and backup versions are separate.
        ceiling = scopes.get(sha)
        if ceiling is None:
            ceiling = db.execute("SELECT coalesce(max(id),0) FROM prints WHERE first<=?",
                                 (stamps[files[sha]],)).fetchone()[0]
        # A deliberately purged archive must not be re-imported from an
        # offline peer or a recovery copy by the background matcher.
        db.execute("""INSERT OR IGNORE INTO removed_archives
                   SELECT print_id FROM print_files WHERE sha=? AND print_id<=?
                   AND print_id IN (SELECT id FROM prints WHERE open=0)""", (sha, ceiling))
        db.execute("""DELETE FROM print_files WHERE sha=? AND print_id<=?
                     AND print_id IN (SELECT id FROM prints WHERE open=0)""", (sha, ceiling))
        db.execute("""DELETE FROM slice_files WHERE sha=?
                   AND NOT EXISTS (SELECT 1 FROM print_files WHERE sha=?)
                   AND NOT EXISTS (SELECT 1 FROM queued_uploads WHERE sha=?)""", (sha, sha, sha))
        db.execute("DELETE FROM recycled_files WHERE sha=?", (sha,))
        db.execute("DELETE FROM file_info WHERE sha=?", (sha,))
        db.execute("DELETE FROM file_placements WHERE sha=?", (sha,))
        if db.execute("SELECT pinned FROM studio_pins WHERE key=? AND pinned=1", (sha,)).fetchone():
            _pin(db, [sha], False)
        purged += 1
    for f, root in roots.items():
        if root in targets:
            db.execute("DELETE FROM file_folders WHERE id=?", (f,))
            db.execute("DELETE FROM hidden_folders WHERE id=?", (f,))
    return dict(deleted=purged, removed=len(targets), skipped=len(keep), protected=blocked)


def expire(history, now=None):
    cutoff = int(time.time() if now is None else now) - RETENTION
    with history.lock, history.connection() as db:
        if history.error or history.pending:
            return
        if not db.execute("""SELECT 1 FROM file_info WHERE trashed BETWEEN 1 AND ?
                  UNION ALL SELECT 1 FROM hidden_folders WHERE trashed<=? LIMIT 1""",
                          (cutoff, cutoff)).fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        folders = {r["id"]: dict(r) for r in db.execute("SELECT * FROM file_folders")}
        _validate_tree(folders)
        previous_paths = _paths(folders)
        result = _purge(history, db, folders, cutoff=cutoff)
        _follow_folders(db, previous_paths)
        if result["removed"]:
            db.execute("UPDATE folder_revision SET revision=revision+1 WHERE id=1")
        return result


def change(history, data, *, references=False):
    result = None
    shapes = {"pin": {"files", "folders"}, "unpin": {"files", "folders"}, "purge": {"files", "folders"}, "empty": set(), "create": {"parent", "name"}, "edit": {"id", "parent", "name"},
              "remove": {"id"}, "move": {"files", "parent"},
              "rename": {"sha", "name"}, "relocate": {"files", "folders", "parent"},
              "trash": {"files", "folders"}, "restore": {"files", "folders"}}
    action = data.get("action")
    if (not isinstance(action, str) or action not in shapes
            or data.keys() != shapes[action] | {"action", "revision"}
            or any(type(data[k]) is not int for k in ("revision", "id", "parent") if k in data)):
        raise HTTPException(400, "文件夹操作格式有误")
    parent = data.get("parent", 0)
    with history.lock, history.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        revision = db.execute("SELECT revision FROM folder_revision WHERE id=1").fetchone()[0]
        if data["revision"] != revision:
            raise HTTPException(409, "文件夹已在其他窗口更新，请刷新后重试")
        folders = {row["id"]: dict(row) for row in db.execute("SELECT * FROM file_folders")}
        if (parent and parent not in folders) or ("id" in data and data["id"] not in folders):
            raise HTTPException(404, "文件夹已不存在")
        hidden = {r[0] for r in db.execute("SELECT id FROM hidden_folders")}
        previous_paths = _paths(folders)
        if action in ("purge", "empty"):
            selected = None
            if action == "purge":
                if (not _keys(data["files"]) or not isinstance(data["folders"], list)
                        or any(type(f) is not int for f in data["folders"])
                        or not 1 <= len(data["files"]) + len(data["folders"]) <= 512):
                    raise HTTPException(400, "请选择 1 至 512 项")
                selected = set(data["files"] + data["folders"])
            _validate_tree(folders)
            result = _purge(history, db, folders, selected)
        elif action in ("move", "relocate", "trash", "restore", "pin", "unpin"):
            before = _roots(db, folders)[0] if action in ("trash", "restore") else {}
            _bulk(db, action, data, folders, hidden, parent)
            if action == "trash":
                _retain(db, _roots(db, folders)[0].keys() - before.keys(), int(time.time()))
            elif action == "restore":
                for sha in before.keys() - _roots(db, folders)[0].keys():
                    db.execute("DELETE FROM recycled_files WHERE sha=? AND filename IS NULL", (sha,))
        elif action == "rename":
            if not _keys([data["sha"]]):
                raise HTTPException(400, "文件标识无效")
            name = _name(data["name"], 180)
            db.execute("INSERT INTO file_info(sha,name) VALUES(?,?) "
                       "ON CONFLICT(sha) DO UPDATE SET name=excluded.name", (data["sha"], name))
        elif parent in hidden or data.get("id") in hidden:
            raise HTTPException(409, "请先从回收站恢复")
        elif action == "remove":
            folder = data["id"]
            if any(f["parent"] == folder for f in folders.values()):
                raise HTTPException(400, "请先移出或删除子文件夹")
            parent = folders[folder]["parent"]
            if parent:
                db.execute("UPDATE file_placements SET folder=? WHERE folder=?", (parent, folder))
            else:
                db.execute("DELETE FROM file_placements WHERE folder=?", (folder,))
            db.execute("DELETE FROM file_folders WHERE id=?", (folder,))
        else:
            if action == "create" and len(folders) >= MAX_FOLDERS:
                raise HTTPException(400, f"最多可建 {MAX_FOLDERS} 个文件夹")
            folder = data.get("id", max(revision, max(folders, default=0)) + 1)
            name = _name(data["name"])
            folders[folder] = dict(id=folder, parent=parent, name=name)
            _validate_tree(folders)
            db.execute("INSERT OR REPLACE INTO file_folders(id,parent,name) VALUES(?,?,?)",
                       (folder, parent, name))
        _follow_folders(db, previous_paths)
        if result is None or result["removed"]:
            db.execute("UPDATE folder_revision SET revision=revision+1 WHERE id=1")
        state = _snapshot(db)
        if references:
            state["references"] = _references(history, db)
        if result is not None:
            state["cleanup"] = result
        return state
