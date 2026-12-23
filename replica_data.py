"""Logical, one-hop snapshots. Never ship a live SQLite file or a filesystem path."""
import base64
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from contextlib import closing

from cryptography.hazmat.primitives.ciphers.aead import AESSIV

import bed_check
import library_backup
import studio_data
import supply_backup
import jobs
import template_catalog
from device_support import configured, retired_template
from device_templates import CUSTOM_ID, MAX_TEMPLATES, normalize

MIB = 1024 * 1024
CHUNK = MIB
MAX_DOCUMENT = 32 * MIB
MAX_INDEX = 2 * MIB
MAX_PARTS = 20000
NODE = re.compile("[a-f0-9]{32}")
SHA = re.compile("[a-f0-9]{64}")
KEY_FILE = "recovery-key.json"
HISTORY = "print-history.sqlite3"
PHOTOS = "bed-samples.sqlite3"
# Never restore SQL from a peer. New columns require a deliberate format decision.
TABLES = {
    "prints": "id,device,printer,task,identity,state,first,seen,ended,progress,layer,layers,errors,slice,open,last_pause,format",
    "print_files": "print_id,sha",
    "folder_revision": "id,revision",
    "file_folders": "id,parent,name",
    "file_placements": "sha,folder",
    "print_queues": "device,revision,items",
    "queued_uploads": "device,entry,filename,plate,sha",
    "queued_file_info": "device,entry,info",
    "reprint_sends": "device,sent",
}
SAMPLE = "id,device,captured,source,origin,plate,bed,label,labeled,image"


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False,
                      separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(valid):
    if not valid:
        raise ValueError("Invalid snapshot")


def is_digest(value):
    return isinstance(value, str) and bool(SHA.fullmatch(value))


def load_file(home, name, default=None):
    path = home / name
    if default is not None and not path.exists():
        return default
    require(not path.is_symlink() and path.stat().st_size <= MAX_DOCUMENT)
    return json.loads(path.read_bytes())


def database(path):
    require(not path.is_symlink())
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("BEGIN")
    return db


def validate(spec, node):
    require(isinstance(node, str) and NODE.fullmatch(node))
    require(isinstance(spec, dict) and type(spec["format"]) is int and spec["format"] in (1, 2, 3, 4))
    current = spec["format"] >= 2
    require(set(spec) == ({"format", "node", "documents", "photos", "slices", "sizes"}
            | ({"images"} if current else set())) and spec["node"] == node)
    images = spec.get("images", [])
    require(isinstance(images, list) and len(images) <= MAX_PARTS)
    sizes = spec["sizes"]
    docs = spec["documents"]
    photos = spec["photos"]
    slices = spec["slices"]
    require(isinstance(sizes, dict) and 3 <= len(sizes) <= MAX_PARTS)
    require(isinstance(docs, dict) and {"history", "templates", "materials"} <= set(docs)
            <= ({"history", "templates", "materials", "sealed"}
                | ({"dataset", "organization"} if current else set())
                | ({"supply"} if spec["format"] >= 3 else set())
                | ({"library"} if spec["format"] == 4 else set())))
    require(spec["format"] != 3 or "supply" in docs)
    require(("library" in docs) == (spec["format"] == 4))
    require(not images or "dataset" in docs)
    # Camera retention is per device. A host can legitimately have over 500 samples.
    require(isinstance(photos, list) and len(photos) <= MAX_PARTS and (not photos or "sealed" in docs))
    require(isinstance(slices, list) and len(slices) <= MAX_PARTS)
    require(all(is_digest(k) and type(n) is int and 0 < n <= MAX_DOCUMENT for k, n in sizes.items()))
    keys = [*slices, *photos, *images, *docs.values()]
    require(len(keys) == len(sizes) and all(is_digest(k) for k in keys) and set(keys) == set(sizes))
    require(all(sizes[k] <= jobs.LIMIT for k in slices) and all(sizes[k] <= MIB for k in photos))
    require(all(sizes[k] <= 320 * 1024 for k in images))
    require(len(encode(spec)) <= MAX_INDEX)
    return spec


def stats(spec):
    return dict(files=len(spec["slices"]), size=sum(spec["sizes"].values()),
                private="sealed" in spec["documents"], photos=len(spec["photos"]) + len(spec.get("images", [])))


def read_tables(db):
    records = {}
    for table, columns in TABLES.items():
        rows = [list(row) for row in db.execute(f"SELECT {columns} FROM {table} ORDER BY rowid")]
        records[table] = rows
    return records


def check_tables(records, spec):
    require(isinstance(records, dict) and records.keys() == TABLES.keys())
    # A valid hash alone does not guarantee a usable restore. Check the keys
    # and constraints of the logical format before promoting any version.
    for key, columns in TABLES.items():
        require(isinstance(records[key], list))
        seen = set()
        width = 2 if key in ("queued_uploads", "queued_file_info") else 1
        for row in records[key]:
            require(isinstance(row, list) and len(row) == len(columns.split(",")))
            require(all(v is None or isinstance(v, str)
                        or (type(v) is int and -2**63 <= v < 2**63)
                        or (type(v) is float and math.isfinite(v)) for v in row))
            pk = tuple(row[:width])
            require(pk not in seen)
            seen.add(pk)
            if key != "prints":
                require(None not in row)
    prints, photos = set(), set()
    for row in records["prints"]:
        require(type(row[0]) is int and all(isinstance(row[i], str) for i in (1, 2, 3, 5)))
        require(all(type(row[i]) in (int, float) for i in (6, 7)) and row[14] in (0, 1))
        require(isinstance(json.loads(row[12] or "[]"), list))
        require(isinstance(json.loads(row[13] or "{}"), dict))
        prints.add(row[0])
        if row[16] is not None and row[4] is not None:
            require(isinstance(row[4], str) and (row[1], row[4]) not in photos)
            photos.add((row[1], row[4]))
    slices = set(spec["slices"])
    require(all(type(idx) is int and idx in prints and key in slices
                for idx, key in records["print_files"]))
    require(all(key in slices and type(plate) is int and plate > 0
                for _, _, _, plate, key in records["queued_uploads"]))
    require(all(isinstance(json.loads(items), list) for _, _, items in records["print_queues"]))
    require(len(records["folder_revision"]) == 1 and records["folder_revision"][0][0] == 1)
    require(all(type(idx) is int and type(parent) is int and isinstance(name, str)
                for idx, parent, name in records["file_folders"]))
    require(all(is_digest(key) and type(folder) is int for key, folder in records["file_placements"]))
    return records


def check_materials(rows):
    # Inventory loads this as a dictionary keyed by the local spool/ribbon ID.
    require(isinstance(rows, list))
    seen = set()
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"])
        require(row["id"] not in seen)
        seen.add(row["id"])
    return rows


def catalog(records, spec, library=None, organization=None):
    """Index local copies for the library. Do not propagate the originating peer's routes."""
    references = {}
    def add(key, device, name, plate, at, file, *, retained=False):
        if not (type(plate) is int and 0 < plate <= 9999):
            plate = 1
        if not retained and (not isinstance(file, str) or not file.lower().endswith(".3mf")):
            file = f"model-{key[:8]}.3mf"
        item = references.setdefault(key, {"sha256": key, "size": spec["sizes"][key], "uses": []})
        if not any(u["plate"] == plate for u in item["uses"]):
            item["uses"].append(dict(kind="cached", device=f"@{spec['node']}:{device}", printer=str(name),
                                     at=at if type(at) in (int, float) else 0,
                                     filename=file, plate=plate))
    if library:
        sliced = {key for key, in library["library_slices"]}
        for key, name, model, raw, at in library["model_projects"]:
            plates = json.loads(raw)
            for plate in plates or [1]:
                add(key, "project" if plates else "attachment", model or "STL", plate, at, name, retained=True)
            if not plates:
                references[key]["attachment"] = True
            elif key not in sliced:
                references[key]["project"] = True
    by_print = dict(records["print_files"])
    for row in reversed(records["prints"]):
        key = by_print.get(row[0])
        if key:
            meta = json.loads(row[13] or "{}")
            add(key, row[1], row[2], meta.get("plate"), row[6], meta.get("filename"))
    for device, _, name, plate, key in records["queued_uploads"]:
        add(key, device, device, plate, 0, name)
    if library:
        for key, _, device, name, plate, at in library["recycled_files"]:
            if name and key not in references:
                add(key, device, device, plate, at, name, retained=True)
    hidden = library_backup.hidden_files(records, organization or {})
    for key in spec["slices"]:
        if key not in references:
            add(key, "backup", "工作室副本", 1, 0, None)
        if key in hidden:
            references[key]["hidden"] = True
    return list(references.values())


def template_data(config):
    """Freeze *definitions*, never subscription URLs or device rows. Reject
    malformed custom definitions instead of copying an unrecognised object."""
    local = config.get("templates", {})
    require(isinstance(local, dict))
    local = {k: v for k, v in local.items() if not retired_template(v)}
    require(len(local) <= MAX_TEMPLATES)
    require(all(CUSTOM_ID.fullmatch(k) for k in local))
    definitions = dict(
        local={k: normalize(v) for k, v in local.items()},
        official=template_catalog.installed(config),
        pinned=template_catalog.retained(config),
        libraries={k: template_catalog.validate(v["catalog"], studio=True)
                   for k, v in template_catalog.subscriptions(config).items() if v.get("catalog")},
    )
    if config.get("publishedTemplates"):
        definitions["published"] = template_catalog.validate(config["publishedTemplates"], studio=True)
    return definitions


def check_templates(value):
    require(isinstance(value, dict) and {"local", "official", "pinned", "libraries"} <= set(value)
            <= {"local", "official", "pinned", "libraries", "published"})
    local, libraries, pinned = value["local"], value["libraries"], value["pinned"]
    require(isinstance(local, dict) and len(local) <= MAX_TEMPLATES)
    require(isinstance(pinned, dict) and isinstance(libraries, dict) and
            len(libraries) <= template_catalog.MAX_SOURCES)
    template_catalog.validate(value["official"])
    for name, data in local.items():
        require(CUSTOM_ID.fullmatch(name))
        template_catalog.check_archived_template(data)
    for name, data in libraries.items():
        require(template_catalog.STUDIO.fullmatch(name))
        template_catalog.validate(data, studio=True)
    for data in pinned.values():
        template_catalog.check_archived_template(data)
    if "published" in value:
        template_catalog.validate(value["published"], studio=True)


def photo_devices(config, key):
    # Read only pre-studio encrypted subscriptions bound to the legacy epoch.
    return {d["id"] for d in configured(config) if d.get("bed_photo_opt_in") and not bed_check.epoch(d)
            and key["photos"].get(d["id"]) == d["bed_photo_opt_in"]}


def seal(secret, node, purpose, data):
    return AESSIV(bytes.fromhex(secret)).encrypt(data, [b"Labtender-DR-1", node.encode(), purpose.encode()])


def unseal(secret, node, purpose, data):
    return AESSIV(bytes.fromhex(secret)).decrypt(data, [b"Labtender-DR-1", node.encode(), purpose.encode()])


def photo_packet(secret, node, row):
    body = [*row[:-1], base64.b64encode(row[-1]).decode("ascii")]
    return seal(secret, node, "bed", encode(body))


class Snapshot:
    """The manifest is small. Slice and photo contents are fetched only when missing."""
    def __init__(self, home, node):
        self.home, self.node = Path(home), node
        self.payloads = {}
        self.beds = {}
        self.images = {}
        self.organization = None
        self.key = None
        self.spec = dict(format=1, node=node, documents={}, photos=[], slices=[], sizes={})
        config = load_file(self.home, "config.json")
        self.capture_prints()
        self.add("materials", encode(check_materials(load_file(self.home, "materials.json", []))))
        self.add("templates", encode(template_data(config)))
        if (self.home / KEY_FILE).exists():
            self.capture_private(config)
        validate(self.spec, node)
        # Old hosts continue to back up the v1 collection. Only a paired
        # reader that advertises studio support will request the extension.
        self.legacy = encode(self.spec)
        self.capture_studio()
        validate(self.spec, node)
        self.studio = encode(self.spec)
        if self.supplies:
            self.add("supply", self.supplies)
            self.spec.update(format=3, images=sorted(self.images))
            validate(self.spec, node)
        self.supply = encode(self.spec)
        if self.library:
            self.add("library", self.library)
            self.spec.update(format=4, images=sorted(self.images))
            validate(self.spec, node)
        self.raw = encode(self.spec)
        self.revision = sha(self.raw)

    def add(self, part, data):
        key = sha(data)
        self.payloads[key] = data
        self.spec["documents"][part] = key
        self.spec["sizes"][key] = len(data)

    def capture_prints(self):
        with closing(database(self.home / HISTORY)) as db:
            records = read_tables(db)
            evidence = supply_backup.snapshot(db, records)
            self.supplies = encode(evidence) if evidence else None
            sizes = self.spec["sizes"]
            for table in ("slice_files", "queued_uploads"):
                for key, n in db.execute(f"SELECT sha,length(content) FROM {table} ORDER BY sha"):
                    require(key not in sizes or sizes[key] == n)
                    sizes[key] = n
            self.spec["slices"] = sorted(sizes)
            library = library_backup.snapshot(db, self.spec["slices"])
            self.library = encode(library) if library else None
            self.add("history", encode(check_tables(records, self.spec)))
            extra = dict(files=[list(r) for r in db.execute("SELECT sha,name,trashed FROM file_info ORDER BY sha")],
                         folders=[list(r) for r in db.execute("SELECT id,trashed FROM hidden_folders ORDER BY id")])
            if extra["files"] or extra["folders"]:
                self.organization = encode(studio_data.organization(extra, records))

    def capture_studio(self):
        path = self.home / PHOTOS
        if path.exists():
            with closing(database(path)) as db:
                db.row_factory = sqlite3.Row
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='sample_info'").fetchone():
                    data = bed_check.dump_shared(db)
                    if data["items"] or data["purged"]:
                        for row in db.execute("SELECT id,digest,length(image) FROM samples JOIN sample_info USING(id) "
                                              "WHERE shared=1 ORDER BY id"):
                            self.images[row[1]] = row[0]
                            self.spec["sizes"][row[1]] = row[2]
                        self.add("dataset", encode(studio_data.validate(data, self.images)))
        if self.organization:
            self.add("organization", self.organization)
        if self.organization or "dataset" in self.spec["documents"]:
            self.spec.update(format=2, images=sorted(self.images))

    def capture_private(self, config):
        self.key = load_file(self.home, KEY_FILE)
        if not self.key.get("enabled"):
            return
        secret = self.key["key"]
        identity = load_file(self.home, "node.json")
        require(identity["nodeId"] == self.node == self.key["node"])
        self.add("sealed", seal(secret, self.node, "config", encode(dict(config=config, identity=identity))))
        selected = photo_devices(config, self.key)
        if selected and (self.home / PHOTOS).exists():
            with closing(database(self.home / PHOTOS)) as db:
                for device in sorted(selected):
                    # Already enrolled pre-studio private copies remain encrypted.
                    # Never include new studio captures in a second, opaque channel.
                    modern = db.execute("SELECT 1 FROM sqlite_master WHERE name='sample_info'").fetchone()
                    exclude = " AND id NOT IN (SELECT id FROM sample_info WHERE shared=1 OR trashed>0)" if modern else ""
                    for row in db.execute(f"SELECT {SAMPLE} FROM samples WHERE device=?{exclude} ORDER BY id", (device,)):
                        packet = photo_packet(secret, self.node, row)
                        key = sha(packet)
                        self.beds[key] = (row[0], device)
                        self.spec["sizes"][key] = len(packet)
                        self.spec["photos"].append(key)

    def block(self, key, offset):
        size = self.spec["sizes"].get(key)
        require(size and 0 <= offset < size and offset % CHUNK == 0)
        length = min(CHUNK, size - offset)
        if key in self.beds or key == self.spec["documents"].get("sealed"):
            require(self.key == load_file(self.home, KEY_FILE))
        if key in self.payloads:
            return self.payloads[key][offset:offset + length]
        if key in self.images:
            with closing(database(self.home / PHOTOS)) as db:
                row = db.execute("SELECT image FROM samples JOIN sample_info USING(id) "
                                 "WHERE id=? AND digest=? AND shared=1", (self.images[key], key)).fetchone()
                require(row and sha(row[0]) == key)
                return row[0]
        if key in self.beds:
            sample, device = self.beds[key]
            require(device in photo_devices(load_file(self.home, "config.json"), self.key))
            with closing(database(self.home / PHOTOS)) as db:
                row = db.execute(f"SELECT {SAMPLE} FROM samples WHERE id=? AND device=?",
                                 (sample, device)).fetchone()
                require(row)
                packet = photo_packet(self.key["key"], self.node, row)
                require(sha(packet) == key)
                return packet
        with closing(database(self.home / HISTORY)) as db:
            for table in ("slice_files", "queued_uploads"):
                row = db.execute(f"SELECT rowid FROM {table} WHERE sha=? LIMIT 1", (key,)).fetchone()
                if row:
                    with db.blobopen(table, "content", row[0], readonly=True) as blob:
                        require(len(blob) == size)
                        blob.seek(offset)
                        return blob.read(length)
        raise ValueError("Snapshot changed")
