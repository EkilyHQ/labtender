"""Mark a previous operator-approved inference list, without creating or changing any roll link.

Default is read-only. Point --evidence at a private directory containing a
pre-backfill history.sqlite3 and the two JSON tuple lists; never upload it.
"""
import argparse
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing


def database(path, writable=False):
    return sqlite3.connect(path.resolve(strict=True).as_uri() + ("?mode=rw" if writable else "?mode=ro"), uri=True)


def mark(path, evidence, apply=False):
    rows = []
    for name in ("inferred.json", "aliases.json"):
        raw = json.loads((evidence / name).read_bytes())
        if not isinstance(raw, list):
            raise ValueError("invalid list")
        for row in raw:
            if not (isinstance(row, list) and len(row) == 4 and type(row[0]) is int
                    and isinstance(row[1], str) and len(row[1]) <= 64 and re.fullmatch("[A-F0-9]{6}", row[2])
                    and re.fullmatch("[a-f0-9]{24}", row[3])):
                raise ValueError("invalid inference")
            rows.append(tuple(row))
    if not rows or len(set(rows)) != len(rows):
        raise ValueError("empty or duplicate inference")
    with closing(database(evidence/"history.sqlite3")) as before, closing(database(path, apply)) as db, db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        run = "SELECT device,identity,task,first,ended,state FROM prints WHERE id=?"
        link = "SELECT 1 FROM run_rolls WHERE print_id=? AND kind=? AND rgb=? AND tag=?"
        for row in rows:
            original = before.execute(run, row[:1]).fetchone()
            if (not original or original[-1] != "FINISH" or original != db.execute(run, row[:1]).fetchone()
                    or before.execute(link, row).fetchone() or not db.execute(link, row).fetchone()):
                raise ValueError("history mismatch or pre-existing link; no changes made")
        if apply:
            db.executemany("INSERT OR IGNORE INTO inferred_rolls(print_id,kind,rgb,tag) VALUES(?,?,?,?)", rows)
        return dict(verified=len(rows), marked=db.total_changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(mark(args.history, args.evidence, args.apply))
