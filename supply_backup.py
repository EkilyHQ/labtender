"""Portable v3 supply evidence. No runtime sessions, cache, access codes or raw tag UIDs."""
import re
from collections import Counter

from pydantic import BaseModel, Field

from feed_tracker import Feed, Point, MAX_CHANGES

COLUMNS = {
    "run_rolls": "print_id,kind,rgb,tag",
    "inferred_rolls": "print_id,kind,rgb,tag",
    "run_supply": "print_id,partial,selection",
    "supply_events": "print_id,seq,stamp,layer,payload,timing",
    "supply_notes": "print_id,seq,tag,revision",
    "removed_archives": "print_id",
    "slice_proofs": "print_id,sha,plate,model",
}
SHA = re.compile(r"[0-9a-f]{64}")
TAG = re.compile(r"(?:[a-f0-9]{24})?")


class Selection(BaseModel):
    model_config = Feed.model_config
    sha: str = Field(pattern="^[0-9a-f]{64}$")
    plate: int = Field(ge=1, le=9999)
    items: list[Feed] = Field(max_length=32)


def snapshot(db, history):
    known = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    data = {k: [list(row) for row in db.execute(f"SELECT {cols} FROM {k} ORDER BY rowid")] if k in known else []
            for k, cols in COLUMNS.items()}
    return check(data, history) if any(data.values()) else None


def check(data, history):
    def require(ok):
        if not ok:
            raise ValueError("invalid supply evidence")
    require(isinstance(data, dict) and data.keys() == COLUMNS.keys())
    prints = {r[0] for r in history["prints"] if r[16] is None}
    runs, observations, legacy = set(), set(), set()
    counters = Counter()
    for table, columns in COLUMNS.items():
        rows = data[table]
        require(isinstance(rows, list))
        seen = set()
        for row in rows:
            require(isinstance(row, list) and len(row) == len(columns.split(",")))
            idx = row[0]
            require(type(idx) is int and idx in prints)
            key = tuple(row if table in ("run_rolls", "inferred_rolls", "slice_proofs") else
                        row[:2] if table in ("supply_events", "supply_notes") else [idx])
            require(key not in seen)
            seen.add(key)
            if table == "run_supply":
                require(type(row[1]) is int and row[1] in (0, 1))
                if row[2] is not None:
                    require(isinstance(row[2], str))
                    Selection.model_validate_json(row[2])
                runs.add(idx)
            elif table == "supply_events":
                _, seq, stamp, layer, raw, timing = row
                counters[idx] += 1
                require(idx in runs and type(seq) is int and seq == counters[idx] <= MAX_CHANGES)
                require(isinstance(raw, str) and isinstance(timing, str))
                entry = Feed.model_validate_json(raw)
                point = Point.model_validate_json(timing)
                require(type(stamp) in (int, float) and stamp == point.stamp and
                        (layer is None or type(layer) is int) and layer == point.layer)
                if not entry.tag:
                    observations.add((idx, seq))
            elif table == "supply_notes":
                require(type(row[1]) is int and key in observations and TAG.fullmatch(row[2])
                        and type(row[3]) is int and 0 < row[3] < 2**63)
            elif table == "slice_proofs":
                require(SHA.fullmatch(row[1]) and type(row[2]) is int and 1 <= row[2] <= 9999
                        and isinstance(row[3], str) and len(row[3]) <= 128)
            elif table in ("run_rolls", "inferred_rolls"):
                require(isinstance(row[1], str) and len(row[1]) <= 64
                        and re.fullmatch("[0-9A-F]{6}", row[2]) and TAG.fullmatch(row[3]))
                if table == "run_rolls":
                    legacy.add(tuple(row))
                else:
                    require(tuple(row) in legacy)
    return data


def restore(db, data, history):
    check(data, history)
    for table, columns in COLUMNS.items():
        names = ",".join("?" for _ in columns.split(","))
        if table == "run_supply":
            columns += ",session"
            names += ",'recovered'"
        db.executemany(f"INSERT INTO {table}({columns}) VALUES ({names})", data[table])
    db.execute("""UPDATE run_supply SET changes=(SELECT COUNT(*) FROM supply_events
               WHERE supply_events.print_id=run_supply.print_id)""")
