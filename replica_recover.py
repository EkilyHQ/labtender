"""Offline operations only. No network, service switching or printer commands."""
import argparse
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from bed_check import Photos, restore_samples
from print_history import History
from replica_data import (HISTORY, KEY_FILE, NODE, SAMPLE, TABLES, encode, load_file,
                          require, stats, unseal)
from replica_store import SNAP, Store, atomic, location, stored_spec


def protect(home, key_out):
    """A recovery kit must be kept separately from both data and replica storage."""
    node = load_file(home, "node.json")["nodeId"]
    require(NODE.fullmatch(node) and not key_out.resolve().is_relative_to(home.resolve()))
    require(not key_out.resolve().is_relative_to(location(home).resolve()))
    old = load_file(home, KEY_FILE, {})
    if old:
        require(old["node"] == node)
    secret = old["key"] if old else AESSIV.generate_key(bit_length=512).hex()
    key = dict(node=node, key=secret)
    with os.fdopen(os.open(key_out, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                          getattr(os, "O_BINARY", 0), 0o600), "wb") as out:
        out.write(encode(key))
        out.flush()
        os.fsync(out.fileno())
    atomic(home / KEY_FILE, encode(dict(**key, enabled=True, photos={})))


def private_files(store, spec, root, key_path):
    require("sealed" in spec["documents"])
    key = json.loads(key_path.read_bytes())
    require(key["node"] == spec["node"])

    def decrypt(purpose, digest):
        return json.loads(unseal(key["key"], key["node"], purpose, store.read(spec, digest)))
    private = root / "private-review"
    private.mkdir(mode=0o700)
    secrets = decrypt("config", spec["documents"]["sealed"])
    require(secrets["identity"]["nodeId"] == spec["node"])
    for name, field in (("node.json", "identity"), ("config.json", "config")):
        atomic(private / name, encode(secrets[field]))
    if spec["photos"]:
        with Photos(private, secrets["config"]).database(create=True) as db:
            for digest in spec["photos"]:
                row = decrypt("bed", digest)
                row[-1] = base64.b64decode(row[-1], validate=True)
                db.execute(f"INSERT INTO samples({SAMPLE}) VALUES(?,?,?,?,?,?,?,?,?,?)", row)


def reconstruct(store, spec, path, *, export_unlisted=False):
    """Rebuild known tables only. Keep all live queues and open jobs quarantined."""
    docs = spec["documents"]
    records = json.loads(store.read(spec, docs["history"]))
    review = path / "queue-review"
    review.mkdir(mode=0o700)
    held = {k: records[k] for k in ("print_queues", "queued_uploads", "queued_file_info", "reprint_sends")}
    opened = [row for row in records["prints"] if row[14]]
    atomic(review / "records.json", encode(dict(columns=TABLES, pending=held, openJobs=opened)))
    definitions = store.read(spec, docs["templates"])
    atomic(path / "templates.json", definitions)
    # The existing template import picker accepts one definition per file.
    # Never construct paths from free-text model or template names.
    from device_support import retired_template
    local = {k: v for k, v in json.loads(definitions)["local"].items() if not retired_template(v)}
    if local:
        portable = path / "templates"
        portable.mkdir(mode=0o700)
        for key, template in local.items():
            atomic(portable / (key + ".json"), encode(template))
    atomic(path / "materials.json", store.read(spec, docs["materials"]))
    # Include every original in the recovery kit. Orphaned uploads must not become runnable.
    queued = {row[4] for row in records["queued_uploads"]}
    named = {key for _, key in records["print_files"]} | queued
    library = json.loads(store.read(spec, docs["library"])) if "library" in docs else None
    if library:
        named.update(row[0] for row in library["model_projects"])
        named.update(row[0] for row in library["recycled_files"] if row[3] is not None)
    # An old recovery point can contain bytes with no remaining file identity.
    # Never guess a type, ownership, name, or whether the item was in trash.
    unlisted = sorted(set(spec["slices"]) - named)
    if unlisted:
        originals = path / "originals-review"
        originals.mkdir(mode=0o700)
        atomic(originals / "index.json", encode({k: spec["sizes"][k] for k in unlisted}))
    history = History(path / HISTORY)
    with closing(history.connection()) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("DELETE FROM folder_revision")
        for k in spec["slices"]:
            data = store.read(spec, k)
            if k in queued:
                atomic(review / (k + ".3mf"), data)
            if export_unlisted and k not in named:
                atomic(originals / (k + ".bin"), data)
            db.execute("INSERT INTO slice_files VALUES (?, ?)", (k, data))
        for table in ("prints", "print_files", "file_folders", "folder_revision", "file_placements"):
            cols = TABLES[table]
            values = ",".join("?" for _ in cols.split(","))
            if table == "prints":
                for row in opened:
                    row[5], row[8], row[14] = "UNKNOWN", row[7], 0
            db.executemany(f"INSERT INTO {table}({cols}) VALUES ({values})", records[table])
        if library:
            import library_backup
            library_backup.restore(db, library, spec["slices"])
        if "supply" in docs:
            import supply_backup
            supply_backup.restore(db, json.loads(store.read(spec, docs["supply"])), records)
        if "organization" in docs:
            extras = json.loads(store.read(spec, docs["organization"]))
            db.executemany("INSERT INTO file_info VALUES (?,?,?)", extras["files"])
            db.executemany("INSERT INTO hidden_folders VALUES (?,?)", extras["folders"])
        dataset = store.dataset(spec)
        dataset["purged"].update(store.deleted(spec["node"]))
        if dataset["items"] or dataset["purged"]:
            photos = Photos(path, {"devices": []})
            with photos.database(create=True) as target:
                restore_samples(target, dataset, lambda key: store.read(spec, key))
            photos.expire()
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        require(not db.execute("PRAGMA foreign_key_check").fetchone())
        require(db.execute("SELECT count(*) FROM print_queues").fetchone()[0] == 0)


def restore(store, source, output, key=None, *, export_unlisted=False):
    require(not output.exists() and not output.is_symlink())
    require(not output.resolve().is_relative_to(store.root.resolve()))
    spec = stored_spec(source)
    store.inspect(spec, force=True)
    # Only publish a fully reconstructed directory. The running data directory
    # and the backup are never replaced, even on an incorrect recovery key.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".restore-") as temp:
        root = Path(temp) / "recovered"
        root.mkdir(mode=0o700)
        if key:
            private_files(store, spec, root, key)
        reconstruct(store, spec, root, export_unlisted=export_unlisted)
        require(not output.exists() and not output.is_symlink())
        root.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for action in ("protect", "unprotect"):
        p = subs.add_parser(action)
        p.add_argument("--data", type=Path, required=True)
        if action == "protect":
            p.add_argument("--key-out", type=Path, required=True)
    for action in ("list", "verify", "restore"):
        p = subs.add_parser(action)
        p.add_argument("--store", type=Path, required=True)
        if action != "list":
            p.add_argument("--snapshot", required=True)
        if action == "restore":
            p.add_argument("--output", required=True, type=Path)
            p.add_argument("--key", type=Path)
            p.add_argument("--export-unlisted", action="store_true",
                           help="Copy unindexed originals to originals-review for manual identification")
    args = parser.parse_args()
    if args.command == "protect":
        protect(args.data, args.key_out)
        print("已开启加密配置备份。请在其他介质上妥善保管恢复密钥。")
    elif args.command == "unprotect":
        key = load_file(args.data, KEY_FILE)
        atomic(args.data / KEY_FILE, encode(dict(key, enabled=False, photos={})))
        print("已关闭后续加密备份，旧副本按原保留策略处理。")
    else:
        store = Store(args.store)
        require(store.versions.is_dir())
        if args.command == "list":
            for path in store.manifest_paths():
                try:
                    spec = stored_spec(path)
                    print(path.name, datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                          json.dumps(stats(spec)))
                except (OSError, ValueError, TypeError, RecursionError):
                    print(path.name, "清单损坏")
            return
        require(SNAP.fullmatch(args.snapshot))
        src = store.versions / args.snapshot
        if args.command == "verify":
            store.inspect(stored_spec(src), force=True)
            print("清单与全部对象校验通过。")
        else:
            restore(store, src, args.output, args.key, export_unlisted=args.export_unlisted)
            if (args.output / "originals-review").exists():
                print("有缺少文件记录的原件，见 originals-review/index.json。请人工核对。")
            print("已恢复到独立目录。请核对原设备，队列及未结束记录见 queue-review，未启动任何任务。")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, InvalidTag, sqlite3.Error, RecursionError):
        raise SystemExit("操作失败，请检查可用空间、版本完整性、密钥和输出路径。") from None
