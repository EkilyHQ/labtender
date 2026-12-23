"""The studio dataset wire format contains no image data, addresses, tokens or tickets."""
from __future__ import annotations

import io
import math
import re
import time
from PIL import Image

import bed_check

SHA = re.compile("[a-f0-9]{64}")
DEVICE = re.compile("[a-zA-Z0-9_-]{1,96}")
LIMIT = 20_000


def require(test):
    if not test:
        raise ValueError("Invalid dataset")


def text(value, maximum=160):
    return isinstance(value, str) and 0 < len(value) <= maximum and value.isprintable()


def stamp(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 2**42


def expired(item):
    return bool(item["trashed"] and item["trashed"] + bed_check.RETENTION <= time.time())


def check_tombstones(value):
    require(isinstance(value, dict) and all(bed_check.ITEM_ID.fullmatch(k)
            and type(v) is int and stamp(v) for k, v in value.items()))
    return value


def validate(data, images=None):
    require(isinstance(data, dict) and data.keys() == {"items", "purged"})
    deleted = check_tombstones(data["purged"])
    items = data["items"]
    require(isinstance(items, list) and len(items) <= LIMIT)
    ids = set()
    for row in items:
        require(isinstance(row, dict) and row.keys() == {
            "id", "device", "captured", "source", "origin", "plate", "bed", "label", "labeled",
            "sha256", "shared", "excluded", "trashed", "revision", "printer", "task", "history"})
        key = row["id"]
        require(bed_check.ITEM_ID.fullmatch(key) and key not in ids and key not in deleted)
        ids.add(key)
        require(row["shared"] is True and type(row["excluded"]) is bool and SHA.fullmatch(row["sha256"]))
        require(DEVICE.fullmatch(row["device"]) and text(row["printer"]) and stamp(row["captured"]))
        require(row["source"] in ("auto", "web", "mcp") and text(row["origin"], 40))
        require(row["bed"] is None or text(row["bed"]))
        require(row["plate"] is None or type(row["plate"]) is int and 1 <= row["plate"] <= 9999)
        require(type(row["revision"]) is int and 0 <= row["revision"] <= 2**53)
        require(type(row["trashed"]) is int and stamp(row["trashed"]))
        task = row["task"]
        require(isinstance(task, dict) and task.keys() <= {"record", "entry", "sha256", "name"})
        if "sha256" in task:
            require(SHA.fullmatch(task["sha256"]))
        if "name" in task:
            require(text(task["name"], 256))
        for field in ("entry", "record"):
            require(task.get(field) is None or type(task[field]) is int and 0 < task[field] < 2**63)
        events = row["history"]
        require(isinstance(events, list) and len(events) <= row["revision"] + 1)
        for event in events:
            require(isinstance(event, dict) and event.keys() == {"at", "label", "actor"}
                    and event["label"] in bed_check.LABELS and stamp(event["at"]) and text(event["actor"]))
        require(row["label"] == (events[-1]["label"] if events else "pending"))
        require(row["labeled"] == (events[-1]["at"] if events else None))
    if images is not None:
        require(set(images) == {r["sha256"] for r in items})
    return data


def check_image(raw):
    require(0 < len(raw) <= 320 * 1024)
    with Image.open(io.BytesIO(raw), formats=("JPEG",)) as image:
        require(max(image.size) <= 1024)
        image.load()
    return raw


def organization(info, records):
    require(isinstance(info, dict) and info.keys() == {"files", "folders"})
    folders = {row[0] for row in records["file_folders"]}
    for part, width in (("files", 3), ("folders", 2)):
        rows = info[part]
        require(isinstance(rows, list) and len(rows) <= LIMIT)
        seen = set()
        for row in rows:
            require(isinstance(row, list) and len(row) == width and row[0] not in seen)
            seen.add(row[0])
            require(type(row[-1]) is int and stamp(row[-1]))
            if part == "files":
                require(SHA.fullmatch(row[0]) and (row[1] == "" or text(row[1], 180)))
            else:
                require(type(row[0]) is int and row[0] in folders)
    return info


def snapshot(value):
    return {k: v for k, v in value.items() if k not in ("originKey", "physical")}


def annotate(index, cmd, actor):
    """Transactional changes to shared samples. No path, image or capture grant."""
    from studio_plans import require as check
    data, at = cmd["data"], cmd["at"]
    source, action, changes = data["source"], data["action"], data["changes"]
    check(index.authorized(source) and action in (*bed_check.LABELS, *bed_check.ACTIONS)
          and isinstance(changes, list) and 1 <= len(changes) <= 100)
    rows = index.records.copy()
    seen = set()
    for change in changes:
        key = change["ref"]
        old = rows.get(key)
        check(key not in seen and old and old["type"] == "sample" and old["source"] == source
              and old["scope"] == "borrowed" and not old["deleted"], "照片已移除，请刷新")
        seen.add(key)
        item = old["value"]
        check(item["shared"] and item["revision"] == change["revision"], "照片已更新，请刷新后核对")
        check(bool(item["trashed"]) == (action in ("purge", "restore"))
              and (action == "purge" or not item["trashed"] or item["trashed"] + bed_check.RETENTION > at),
              "回收站状态已变化，请刷新")
        value = dict(item, revision=item["revision"] + 1)
        if action in bed_check.LABELS:
            check(not item["excluded"], "请先将照片加入数据集")
            event = dict(at=at, label=action, actor=actor)
            value.update(label=action, labeled=at, history=[*item["history"], event])
        elif action in ("exclude", "include"):
            value.update(excluded=action == "exclude")
        elif action != "purge":
            value.update(trashed=at if action == "trash" else 0)
        validate(dict(items=[snapshot(value)], purged={}))
        rows[key] = dict(old, value=value, author=cmd["by"], received=at, revision=old["revision"] + 1,
                         deleted=action == "purge")
    index.records = rows
    return dict(ok=True)
