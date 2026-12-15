"""A dashboard's virtual file tree. Never move a BLOB or change an upload's lifetime."""
import re
import unicodedata

from fastapi import HTTPException

MAX_FOLDERS = 256
MAX_DEPTH = 12


def _snapshot(db):
    return {
        "revision": db.execute("SELECT revision FROM folder_revision WHERE id=1").fetchone()[0],
        "folders": [dict(row) for row in db.execute("SELECT id,parent,name FROM file_folders ORDER BY id")],
        "placements": dict(db.execute("SELECT sha,folder FROM file_placements")),
    }


def read(history):
    with history.lock:
        return _snapshot(history.connection())


def _name(value):
    if not isinstance(value, str):
        raise HTTPException(400, "请填写文件夹名称")
    value = unicodedata.normalize("NFC", value.strip())
    if (not 1 <= len(value) <= 64 or not value.isprintable() or value in (".", "..")
            or "/" in value or "\\" in value):
        raise HTTPException(400, "请使用 1 至 64 个字符，名称不能包含斜杠或控制字符")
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


def change(history, data):
    shapes = {"create": {"parent", "name"}, "edit": {"id", "parent", "name"},
              "remove": {"id"}, "move": {"files", "parent"}}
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
        if action == "move":
            # A merged catalog can contain temporary or peer-only objects. A
            # placement is just a content identity, never authority to read it.
            files = data["files"]
            if (not isinstance(files, list) or not 1 <= len(files) <= 512 or
                    not all(isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha) for sha in files)):
                raise HTTPException(400, "请一次选择 1 至 512 个文件")
            if parent:
                db.executemany("INSERT OR REPLACE INTO file_placements(sha,folder) VALUES(?,?)",
                               ((sha, parent) for sha in files))
            else:
                db.executemany("DELETE FROM file_placements WHERE sha=?", ((sha,) for sha in files))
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
            folder = data.get("id", revision + 1)
            name = _name(data["name"])
            folders[folder] = dict(id=folder, parent=parent, name=name)
            _validate_tree(folders)
            db.execute("INSERT OR REPLACE INTO file_folders(id,parent,name) VALUES(?,?,?)",
                       (folder, parent, name))
        db.execute("UPDATE folder_revision SET revision=revision+1 WHERE id=1")
        return _snapshot(db)
