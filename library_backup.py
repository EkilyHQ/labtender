"""Portable library identities. No credentials, upload sessions or dispatch authority."""
import json
import re
import time

from studio_data import DEVICE, LIMIT, SHA, stamp, text


# Keep this list independent of a remote document. Never execute peer-supplied SQL.
COLUMNS = {
    "model_projects": "sha,filename,model,plates,stamp",
    "library_slices": "sha",
    "recycled_files": "sha,last_print,device,filename,plate,stamp",
    "studio_pins": "key,stamp,pinned",
}


def require(value):
    if not value:
        raise ValueError("Invalid library metadata")


def filename(name):
    return (text(name, 255) and len(name.encode()) <= 255 and name not in (".", "..")
            and "/" not in name and "\\" not in name)


def snapshot(db, slices):
    data = {name: [list(row) for row in db.execute(f"SELECT {cols} FROM {name} ORDER BY 1")]
            for name, cols in COLUMNS.items()}
    return check(data, slices) if any(data.values()) else None


def check(data, slices):
    require(isinstance(data, dict) and data.keys() == COLUMNS.keys())
    stored = set(slices)
    for name, cols in COLUMNS.items():
        rows = data[name]
        require(isinstance(rows, list) and len(rows) <= (65536 if name == "studio_pins" else LIMIT))
        seen = set()
        for row in rows:
            require(isinstance(row, list) and len(row) == len(cols.split(",")))
            key = row[0]
            require(isinstance(key, str) and key not in seen)
            seen.add(key)
            if name == "studio_pins":
                require(re.fullmatch(r"(?:d:)?[0-9a-f]{64}", key))
            else:
                require(SHA.fullmatch(key))

    sliced = {key for key, in data["library_slices"]}
    projects = set()
    for key, name, model, raw, at in data["model_projects"]:
        require(key in stored and filename(name) and stamp(at) and (model == "" or text(model, 160)))
        require(isinstance(raw, str) and len(raw) <= 1024)
        plates = json.loads(raw)
        require(isinstance(plates, list) and len(plates) <= 64
                and all(type(n) is int and 1 <= n <= 9999 for n in plates)
                and len(plates) == len(set(plates)))
        if plates:
            require(name.lower().endswith((".stl", ".3mf")))
            if key in sliced:
                require(name.lower().endswith(".3mf"))
        else:
            # History.files distinguishes an opaque attachment by this exact value.
            require(raw == "[]" and key not in sliced and not name.lower().endswith((".stl", ".3mf")))
        projects.add(key)
    require(sliced <= projects)
    for key, ceiling, device, name, plate, at in data["recycled_files"]:
        require(type(ceiling) is int and 0 <= ceiling < 2**63 and type(at) is int and stamp(at))
        # A trash marker for a folder or remote-only entry has no owned bytes.
        if name is None:
            require(device is None and plate is None)
        else:
            require(key in stored and filename(name) and name.lower().endswith(".3mf")
                    and isinstance(device, str) and DEVICE.fullmatch(device)
                    and type(plate) is int and 1 <= plate <= 9999)
    limit = time.time_ns() // 1000 + 300_000_000
    for _, at, pinned in data["studio_pins"]:
        require(type(at) is int and 0 < at <= limit and type(pinned) is int and pinned in (0, 1))
    return data


def restore(db, data, slices):
    check(data, slices)
    for name, cols in COLUMNS.items():
        values = ",".join("?" for _ in cols.split(","))
        db.executemany(f"INSERT INTO {name}({cols}) VALUES ({values})", data[name])


def hidden_files(history, organization):
    """Folder trash covers descendants. An independent child can stay in trash longer."""
    hidden = {folder for folder, _ in organization.get("folders", [])}
    parents = {folder: parent for folder, parent, _ in history["file_folders"]}
    for _ in range(len(parents)):
        more = {folder for folder, parent in parents.items() if parent in hidden} - hidden
        if not more:
            break
        hidden.update(more)
    keys = {key for key, _, at in organization.get("files", []) if at}
    keys.update(key for key, folder in history["file_placements"] if folder in hidden)
    return keys
