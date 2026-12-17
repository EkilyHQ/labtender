"""One-time operator-authorized migration of an explicit photo snapshot on the source host."""

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] if __file__ != "<stdin>" else Path.cwd()))
import bed_check
import studio_data

DB = "bed-samples.sqlite3"


def check(ok):
    if not ok:
        raise ValueError("Snapshot, device settings or sample data changed, verify before retrying")


def devices(home):
    rows = json.loads((home / "config.json").read_bytes())["devices"]
    return {r["id"]: r for r in rows}


def verify_config(backup, home, selected):
    before, after = devices(backup), devices(home)
    for key in selected:
        original, live = before[key], after[key]
        check(
            original.get("bed_photo_opt_in")
            and original.get("serial")
            and original.get("serial") == live.get("serial")
            and live.get("bed_photo_opt_in")
        )
        check(
            bed_check.epoch(live)
            or (
                not live.get("bed_photo_policy")
                and not original.get("bed_photo_policy")
                and live["bed_photo_opt_in"] == original["bed_photo_opt_in"]
            )
        )
    return {k: before[k]["name"] for k in selected}


def photos(folder):
    db = sqlite3.connect((folder / DB).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def snapshot(old, names):
    check(old.execute("pragma integrity_check").fetchone()[0] == "ok")
    data = {}
    for row in old.execute("SELECT * FROM samples"):
        if row["device"] in names:
            raw = studio_data.check_image(row["image"])
            data[row["id"]] = (tuple(row)[:-1], hashlib.sha256(raw).hexdigest())
    return data


def migrate(db, names, expected):
    """Caller owns a single transaction. Never change samples, labels or references."""
    db.row_factory = sqlite3.Row
    count = 0
    labels = Counter()
    for key, (fields, digest) in expected.items():
        row = db.execute("SELECT * FROM samples WHERE id=?", (key,)).fetchone()
        check(
            row is not None
            and tuple(row)[:-1] == fields
            and row["device"] in names
            and hashlib.sha256(row["image"]).hexdigest() == digest
        )
        check(not db.execute("SELECT 1 FROM sample_tombstones WHERE id=?", (key,)).fetchone())
        labels[row["label"]] += 1
        info = db.execute("SELECT * FROM sample_info WHERE id=?", (key,)).fetchone()
        if info:
            check(info["digest"] in (None, "", digest))
            if info["shared"] and info["digest"] == digest:
                continue
            db.execute(
                "UPDATE sample_info SET digest=?,shared=1,revision=revision+1 WHERE id=?", (digest, key)
            )
        else:
            history = []
            if row["label"] in bed_check.LABELS:
                history.append(dict(label=row["label"], at=row["labeled"], actor="本机"))
            db.execute(
                "INSERT INTO sample_info VALUES(?,?,1,0,0,1,?,'{}',?)",
                (key, digest, names[row["device"]], json.dumps(history)),
            )
        count += 1
    shared = studio_data.validate(bed_check.dump_shared(db))
    check(set(expected) <= {r["id"] for r in shared["items"]})
    return dict(
        photos=len(expected),
        changed=count,
        labels=dict(labels),
        unique=len({v[1] for v in expected.values()}),
    )


def request(path, data=None):
    origin = "http://127.0.0.1:8081"
    req = Request(
        origin + path,
        headers={"Origin": origin, "X-Labtender": "manage", "Content-Type": "application/json"},
        data=None if data is None else json.dumps(data).encode(),
    )
    with build_opener(ProxyHandler({})).open(req, timeout=20) as reply:
        return json.load(reply)


def main(backup, selected, apply, expected_count):
    home = Path.home() / ".config/labtender"
    check(home.resolve() != backup.resolve() and not backup.stat().st_mode & 0o077)
    names = verify_config(backup, home, selected)
    with photos(backup) as old, closing(sqlite3.connect(":memory:")) as trial:
        records = snapshot(old, names)
        check(len(records) == expected_count)
        old.backup(trial)
        print("snapshot", migrate(trial, names, records))
        check(migrate(trial, names, records)["changed"] == 0)
    if not apply:
        return
    with closing(sqlite3.connect((home / DB).resolve().as_uri() + "?mode=rw", uri=True, timeout=5)) as live:
        with live:
            live.execute("BEGIN IMMEDIATE")
            verify_config(backup, home, selected)
            result = migrate(live, names, records)
            check(migrate(live, names, records)["changed"] == 0)
        print("committed", result)
    for device in selected:
        state = request("/manage/devices")
        (row,) = [r for r in state["devices"] if r["id"] == device]
        if row.get("saveBedPhotos"):
            continue
        check(row.get("legacyBedPhotos") is True)
        verify_config(backup, home, selected)
        check(
            request(
                "/manage/save",
                dict(
                    version=state["version"], id=device, saveBedPhotos=True, bedPhotoPolicy=bed_check.POLICY
                ),
            ).get("ok")
        )
    check(all(bed_check.epoch(devices(home)[k]) for k in selected))
    print("studio policy active", selected)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backup", type=Path, required=True)
    p.add_argument("--devices", nargs="+", required=True)
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    main(args.backup, args.devices, args.apply, args.count)
