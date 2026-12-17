"""Per-run supply evidence. Never infer a past feeder from the current inventory."""
import json
import re
from collections import defaultdict
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

import extrusion_index
from telemetry import integer
from materials import color_fields, tray_color

DDL = """
CREATE TABLE IF NOT EXISTS run_supply (
  print_id INTEGER PRIMARY KEY, session TEXT NOT NULL, partial INTEGER NOT NULL,
  selection TEXT, last TEXT, changes INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS supply_events (
  print_id INTEGER NOT NULL, seq INTEGER NOT NULL, stamp REAL NOT NULL, layer INTEGER,
  payload TEXT NOT NULL, timing TEXT NOT NULL, PRIMARY KEY(print_id,seq));
CREATE INDEX IF NOT EXISTS supply_at_layer ON supply_events(print_id,layer);
CREATE TABLE IF NOT EXISTS supply_notes (
  print_id INTEGER NOT NULL, seq INTEGER NOT NULL, tag TEXT NOT NULL, revision INTEGER NOT NULL,
  PRIMARY KEY(print_id,seq));
CREATE TABLE IF NOT EXISTS inferred_rolls (
  print_id INTEGER NOT NULL, kind TEXT NOT NULL, rgb TEXT NOT NULL, tag TEXT NOT NULL,
  PRIMARY KEY(print_id,kind,rgb,tag));
CREATE TRIGGER IF NOT EXISTS remove_supply AFTER DELETE ON prints BEGIN
  DELETE FROM run_supply WHERE print_id=OLD.id;
  DELETE FROM supply_notes WHERE print_id=OLD.id;
  DELETE FROM supply_events WHERE print_id=OLD.id;
  DELETE FROM inferred_rolls WHERE print_id=OLD.id;
  DELETE FROM slice_proofs WHERE print_id=OLD.id;
  DELETE FROM removed_archives WHERE print_id=OLD.id;
END;
"""
# Cap pathological oscillations and the projection of distinct spools per run.
MAX_CHANGES = 8192
MAX_SOURCES = 128
Filament = Annotated[int, Field(ge=1, le=32)]
Nozzle = Annotated[int, Field(ge=1, le=8)]


class Feed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    slot: int = Field(ge=0, le=255)
    nozzle: Nozzle
    filament: Filament | None = None
    kind: str = Field(max_length=64, default="")
    rgb: str | None = Field(pattern=r"^[0-9A-F]{6}$", default=None)
    tag: str = Field(pattern=r"^(?:[0-9a-f]{24})?$", default="")
    name: str | None = Field(max_length=64, default=None)
    profile: str = Field(max_length=64, default="")



class Point(BaseModel):
    """A change is bracketed by two observations. Percent is display-only."""
    model_config = Feed.model_config
    stamp: float = Field(ge=0)
    layer: int | None = Field(default=None, ge=0, le=10**6)
    progress: float | None = Field(default=None, ge=0, le=100)
    line: int | None = Field(default=None, ge=1, le=10**8)
    previous: float | None = Field(default=None, ge=0)
    prevProgress: float | None = Field(default=None, ge=0, le=100)
    prevLayer: int | None = Field(default=None, ge=0, le=10**6)
    prevLine: int | None = Field(default=None, ge=1, le=10**8)
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, ge=0)


class Clock:
    """Keep timing brackets only for layers with observed feed transitions."""

    def __init__(self):
        self.layer = self.start = self.seen = self.speed = None
        self.prev = self.prev_progress = self.prev_layer = self.prev_line = self.last = None
        self.changed = self.running = False
        self.task = self.identity = None

    def track(self, event, data, feed, line):
        name, identity = event["task"], event["identity"]
        if name and (name != self.task or identity and self.identity and identity != self.identity):
            self.__init__()
        self.task = name or self.task
        self.identity = identity or self.identity
        now = event["seen"]
        layer = integer(event["layer"], 10**6)
        active = event["state"] == "RUNNING"
        timely = self.seen is not None and 0 <= now - self.seen <= 4
        speed = (integer(data.get("spd_lvl"), 4), integer(data.get("spd_mag"), 500))
        if layer != self.layer:
            # Interpolate wall time only between two tightly observed layer
            # boundaries with continuous, constant speed and no pauses.
            boundary = ((self.seen + now)/2 if timely and self.running and active and self.layer
                        and self.speed == speed and layer == self.layer + 1 else None)
            if boundary and self.changed and self.start and self.speed == speed:
                event["windows"] = [(self.layer, self.start, boundary)]
            self.start = boundary
            self.layer = layer
            self.changed = False
        elif not timely or self.speed != speed:
            self.start = None
        self.speed, self.seen, self.running = speed, now, active
        if not active or not any(speed):
            self.start = None
        if active and self.last is None and (layer or 0) > 1:
            # A PREPARE packet does not prove the first feeder. Do not bill a
            # newly visible spool for layers that have already been printed.
            event["gap"] = True
        if active and feed:
            # Never carry the line number forward from a stale merged report.
            pos = integer(line, 10**8) or None
            if self.last != feed:
                point = Point(stamp=now, layer=layer, progress=event["progress"], line=pos,
                              previous=self.prev, prevProgress=self.prev_progress,
                              prevLayer=self.prev_layer, prevLine=self.prev_line)
                event["feeds"] = [(point, feed)]
                self.changed = True
            self.prev, self.prev_layer, self.prev_line = now, layer, pos
            self.prev_progress = event["progress"]
            self.last = feed
        if event["state"] not in ("PREPARE", "SLICING", "RUNNING", "PAUSE"):
            self.__init__()


class Portion(BaseModel):
    model_config = Feed.model_config
    filament: Filament
    feed: Feed
    method: Literal["single", "position", "timing", "layer", "unsplit"]
    grams: float = Field(ge=0, le=10**6)
    low: float = Field(ge=0, le=10**6)
    high: float = Field(ge=0, le=10**6)


class Track(BaseModel):
    model_config = Feed.model_config
    partial: bool
    selected: list[Feed] = Field(default_factory=list, max_length=32)
    split: list[Portion] = Field(default_factory=list, max_length=MAX_SOURCES)
    observed: list[Feed] = Field(default_factory=list, max_length=MAX_SOURCES)


def position(label):
    m = re.fullmatch(r"AMS(?: Lite)? ([1-4]) · ([1-4])", label)
    if m:
        return (int(m[1])-1)*4 + int(m[2])-1
    if label in ("外置 1", "外置 2"):
        return 253 + int(label[-1])


def source(item, reports, slot, nozzle, filament=None):
    kind = str(item.get("type") or "").strip().upper()[:64]
    rgb = tray_color({}, item)["color"]
    label = item["label"]
    inventory = getattr(reports, "current", {})
    row = inventory.get(label) if isinstance(inventory, dict) else None
    tag = ""
    profile = str(item.get("profile") or "")[:64]
    name = item.get("colorName")
    if (row and row["id"] == reports.slots.get(label) and row["color"] == rgb
            and row["type"].strip().upper() == kind):
        if row["identified"]:
            tag = row["id"]
        profile = str(row.get("profile") or "")[:64]
        name = color_fields(row).get("colorName") or name
    return Feed(slot=slot, nozzle=nozzle, filament=filament, kind=kind, rgb=rgb,
                name=name, profile=profile, tag=tag)


def selection(plan, slots, supplies, reports, sha, plate):
    """Choices at dispatch. Only telemetry can establish that a tray fed."""
    items = [source(supplies[slot], reports, slot, f["tool"] + 1, f["index"] + 1).model_dump()
             for f, slot in zip(plan["filaments"], slots, strict=True)]
    return dict(sha=sha, plate=plate, items=items)


def explicit(data, slot):
    """Only use an unambiguous, job-scoped status map, never the command echo."""
    mapping = data.get("ams_mapping2")
    if mapping is not None:
        if not isinstance(mapping, list) or len(mapping) > 32:
            return None
        units = []
        for m in mapping:
            if not isinstance(m, dict):
                return None
            a, s = m.get("ams_id"), m.get("slot_id")
            if type(a) is not int or type(s) is not int:
                return None
            units.append(a*4+s if 0 <= a < 4 and 0 <= s < 4 else
                         a if a in (254, 255) and s == 0 else -1)
    else:
        units = data.get("ams_mapping")
        if not isinstance(units, list) or len(units) > 32 or not all(type(i) is int for i in units):
            return None
    if units.count(slot) == 1:
        return units.index(slot) + 1


def observation(items, reports, patch, data, dual):
    # Ignore stale tray_now left over from a previous job and idle/preheating
    # packets. In a dual machine, only the selected tool is extruding; "star"
    # is a future source, and both nozzles may hold filament at once.
    active = [m for m in items if m.get("active")]
    if len(active) != 1:
        return
    item = active[0]
    slot = position(item["label"])
    if slot is None:
        return
    nozzle = item.get("nozzle") if dual else 1
    if dual:
        extruder = (patch.get("device") or {}).get("extruder") or {}
        state = extruder.get("state")
        if (not nozzle or type(state) is not int or state < 0 or 1 + (state >> 8 & 1) != nozzle
                or not any(t.get("id") == nozzle - 1 and type(t.get("snow")) is int
                           for t in extruder.get("info", []))):
            return
    elif "tray_now" not in (patch.get("ams") or {}):
        return
    if item.get("status") != "loaded":
        return
    if slot < 16:
        bits = (data.get("ams") or {}).get("tray_exist_bits")
        if bits is not None and not int(str(bits), 16) & (1 << slot):
            return
    return source(item, reports, slot, nozzle, explicit(data, slot)).model_dump_json()


def save(db, event, created):
    if "session" not in event:
        return
    row = db.execute("""SELECT id FROM prints WHERE device=? AND (task=? OR ?='') AND open=1
                        AND format IS NULL""", (event["device"], event["task"], event["task"])).fetchone()
    if not row:
        return
    key = row[0]
    prev = db.execute("SELECT * FROM run_supply WHERE print_id=?", (key,)).fetchone()
    if prev is None:
        if not created or not event["task"]:
            return  # An existing pre-upgrade job is never a newly observed start.
        session = event["session"]
        partial = int(event.get("late", False))
        choice = last = None
        seq = 0
        db.execute("INSERT INTO run_supply(print_id,session,partial) VALUES(?,?,?)",
                   (key, session, partial))
    else:
        _, session, partial, choice, last, seq = prev
    if session != event["session"] or event.get("gap"):
        partial = 1
    if selected := event.get("selection"):
        encoded = json.dumps(selected, sort_keys=True)
        if choice and choice != encoded:
            partial = 1
        choice = choice or encoded
    for point, current in event.get("feeds", ()):
        if last == current:
            continue
        if seq >= MAX_CHANGES:
            partial = 1
            break
        seq += 1
        db.execute("INSERT INTO supply_events VALUES(?,?,?,?,?,?)",
                   (key, seq, point.stamp, point.layer, current, point.model_dump_json(exclude_none=True)))
        last = current
    for layer, start, end in event.get("windows", ()):
        for seq_no, timing in db.execute("SELECT seq,timing FROM supply_events WHERE print_id=? AND layer=?",
                                         (key, layer)).fetchall():
            point = Point.model_validate_json(timing)
            if start <= point.stamp <= end:
                point.start, point.end = start, end
                db.execute("UPDATE supply_events SET timing=? WHERE print_id=? AND seq=?",
                           (point.model_dump_json(exclude_none=True), key, seq_no))
    if not prev or (partial, choice, last, seq) != tuple(prev)[2:]:
        db.execute("UPDATE run_supply SET partial=?,selection=?,last=?,changes=? WHERE print_id=?",
                   (partial, choice, last, seq, key))


def annotate(payload, assigned):
    row = Feed.model_validate_json(payload)
    if assigned and not row.tag:
        row = Feed.model_validate({**row.model_dump(), "tag": assigned})
    return row


def load(db, only=None):
    """Project only distinct measured supplies. Times and layers stay in history."""
    changes = defaultdict(list)
    partial = set()
    where = " WHERE e.print_id=?" if only else ""
    args = (only,) if only else ()
    for idx, payload, tag in db.execute("""SELECT DISTINCT e.print_id,e.payload,n.tag FROM supply_events e
                                          LEFT JOIN supply_notes n USING(print_id,seq)""" + where, args):
        if len(changes[idx]) >= MAX_SOURCES:
            partial.add(idx)
        else:
            changes[idx].append((payload, tag))
    tracks = {}
    for idx, incomplete, raw, sha, meta in db.execute("""SELECT r.print_id,r.partial,r.selection,f.sha,p.slice
            FROM run_supply r JOIN prints p ON p.id=r.print_id
            LEFT JOIN print_files f ON f.print_id=p.id WHERE p.state='FINISH'""" +
            (" AND p.id=?" if only else ""), args):
        try:
            choice = json.loads(raw) if raw else {}
            verified = bool(sha and choice and choice["sha"] == sha
                            and choice["plate"] == json.loads(meta)["plate"])
            tracks[idx] = Track(partial=bool(incomplete or idx in partial or choice and not verified),
                                selected=choice["items"] if verified else [],
                                observed=[] if idx in partial or choice and not verified else [annotate(s, tag) for s, tag in changes[idx]])
        except (ValueError, KeyError, TypeError, RecursionError):
            tracks[idx] = Track(partial=True)
    return tracks


def union(tracks):
    """Merge observers of one physical run, independent of which dashboard asks.

    A partial observer cannot erase a complete trace. Reconcile all observers
    at once, so a third peer cannot silently clear an earlier disagreement.
    This is a derived projection only. Never change the local raw observations.
    """
    candidates = [t for t in tracks if t and not t.partial]
    if not candidates:
        partials = [t for t in tracks if t]
        if partials and all(t == partials[0] for t in partials):
            return partials[0]
        return Track(partial=True) if partials else None
    if len(candidates) == 1:
        return candidates[0]
    selected = next((t.selected for t in candidates if t.selected), [])
    if any(t.selected and t.selected != selected for t in candidates):
        return Track(partial=True)
    seen = {s.model_dump_json(): s for t in candidates for s in t.observed}
    if len(seen) > MAX_SOURCES:
        return Track(partial=True)
    # An untagged observer may lack the operator's note on the other host.
    # Accept enrichment only for an otherwise identical, single-source run
    # with exactly one positive ID. Do not propagate a note to a refill.
    if (len(seen) == 2 and all(len(t.observed) == 1 and not t.split for t in candidates)
            and len({s.model_dump_json(exclude={"tag"}) for s in seen.values()}) == 1
            and sum(bool(s.tag) for s in seen.values()) == 1):
        seen = {k: s for k, s in seen.items() if s.tag}

    by_material = defaultdict(list)
    for t in candidates:
        per_run = defaultdict(list)
        for part in t.split:
            per_run[part.filament].append(part)
        for k, parts in per_run.items():
            by_material[k].append(parts)
    split = []
    for groups in by_material.values():
        # Network sampling can produce different brackets for the same
        # switch. Keep one whole mass-conserving estimate and the outer
        # envelope only for compatible, overlapping evidence in the same order.
        keys = {tuple(_roll(p.feed) for p in group) for group in groups}
        if len(keys) != 1 or len(split) + len(groups[0]) > MAX_SOURCES:
            continue
        intervals = [(min(p.low for p in row), max(p.high for p in row))
                     for row in zip(*groups) if max(p.low for p in row) <= min(p.high for p in row)]
        if len(intervals) != len(groups[0]):
            continue
        best = min(groups, key=lambda g: (sum(p.high-p.low for p in g),
                                          tuple(p.model_dump_json() for p in g)))
        split.extend(p.model_copy(update={"low": low, "high": high})
                     for p, (low, high) in zip(best, intervals))
    return Track(partial=False, selected=selected, observed=list(seen.values()), split=split)


def bindings(materials, track):
    """Resolve a logical slicer material by map or unique physical tool, never RGB."""
    if track.partial or not materials:
        return {}
    by_tool = defaultdict(set)
    ids = set()
    for m in materials:
        if not m.filament or not m.nozzle or m.filament in ids:
            return {}
        ids.add(m.filament)
        by_tool[m.nozzle].add(m.filament)
    by_slot = defaultdict(set)
    for choice in track.selected:
        if choice.filament not in by_tool[choice.nozzle]:
            return {}
        by_slot[choice.nozzle, choice.slot].add(choice.filament)
    evidence = {}
    unknown = set()
    for obs in track.observed:
        nozzle = obs.nozzle
        candidates = by_slot[nozzle, obs.slot]
        if obs.filament:
            if obs.filament not in by_tool[nozzle] or candidates and obs.filament not in candidates:
                unknown.add(nozzle)
                continue
            target = obs.filament
        elif len(candidates) == 1:
            target = next(iter(candidates))
        elif len(by_tool[nozzle]) == 1:
            target = next(iter(by_tool[nozzle]))
        else:
            # An unmapped substitution might feed any material on this
            # nozzle. A colour match alone does not establish continuity.
            unknown.add(nozzle)
            continue
        evidence[obs.model_dump_json()] = (target, nozzle)
    return {key: f for key, (f, tool) in evidence.items() if tool not in unknown}


def _roll(feed):
    return feed.slot, feed.nozzle, feed.kind, feed.rgb, feed.tag


def _consensus(feeds):
    def same(field):
        values = {getattr(r, field) for r in feeds}
        return next(iter(values)) if len(values) == 1 else None
    # An unsplittable pair of red spools is still red. It is never all
    # charged to either of the two spool IDs.
    return Feed(slot=feeds[0].slot, nozzle=feeds[0].nozzle, kind=same("kind") or "",
                rgb=same("rgb"), name=same("name"), tag=same("tag") or "")


def portions(materials, track):
    """Apply a verified split, or keep just the agreed material properties."""
    if not track or track.partial:
        return []
    linked = bindings(materials, track)
    result = []
    for m in materials:
        rows = [f for f in track.observed if linked.get(f.model_dump_json()) == m.filament]
        if not rows or not m.filament or not m.grams:
            continue
        split = [p for p in track.split if p.filament == m.filament]
        if (split and abs(sum(p.grams for p in split)-m.grams) < 1e-6
                and all(p.low <= p.grams <= p.high <= m.grams + 1e-6 and p.feed in rows for p in split)
                and {_roll(p.feed) for p in split} == {_roll(f) for f in rows}):
            result.extend(split)
        else:
            single = len({_roll(f) for f in rows}) == 1
            result.append(Portion(filament=m.filament, grams=m.grams, low=m.grams, high=m.grams,
                                  method="single" if single else "unsplit", feed=_consensus(rows)))
    return result


def cost_portions(materials, track):
    """Price projection only. Never use this inference for stock or measured totals."""
    if not track or not track.partial:
        return portions(materials, track)
    if not track.observed or track.split or not materials:
        return []
    # A single material needs one unambiguous physical roll. For a multicolour
    # plate also require explicit logical IDs on all observations of that tool.
    result = []
    for m in materials:
        if not (m.nozzle and m.filament and m.grams and m.kind and m.rgb):
            continue
        if sum(x.filament == m.filament for x in materials) != 1:
            continue
        if len(materials) == 1:
            rows = track.observed
            selected = track.selected
        else:
            tool = [f for f in track.observed if f.nozzle == m.nozzle]
            if any(not f.filament or not any(x.filament == f.filament and x.nozzle == f.nozzle
                                             for x in materials) for f in tool):
                continue
            rows = [f for f in track.observed if f.filament == m.filament]
            selected = [f for f in track.selected if f.filament == m.filament]
        if not rows or len({_roll(f) for f in rows}) != 1 or not rows[0].tag:
            continue
        f = rows[0]
        if (f.nozzle, f.kind, f.rgb) != (m.nozzle, m.kind, m.rgb):
            continue
        if any(o.filament not in (None, m.filament) for o in rows):
            continue
        if any(_roll(o) != _roll(f) or o.filament not in (None, m.filament) for o in selected):
            continue
        result.append(Portion(filament=m.filament, feed=f, method="single",
                              grams=m.grams, low=m.grams, high=m.grams))
    return result


def weighted_range(parts, rate):
    """Bound a subtotal at fixed mass per filament, including A → B → A refills.

    Each part can vary within its brackets, but the same gram cannot be spent
    twice. Fill the lowest/highest rates first for conservative bounds. Rate
    zero here can mean 'outside this measured subset', e.g. an unpriced roll.
    """
    by_material = defaultdict(list)
    for p in parts:
        by_material[p.filament].append((rate(p), p))

    def bound(group, high):
        value = sum(r * p.low for r, p in group)
        left = sum(p.grams - p.low for _, p in group)
        for r, p in sorted(group, key=lambda item: item[0], reverse=high):
            take = min(max(0, left), p.high - p.low)
            value += take * r
            left -= take
        return value

    return tuple(sum(bound(group, high) for group in by_material.values()) for high in (False, True))


def boundary(index, curve, point):
    """Conservative interval. Never multiply a print percentage by a weight."""
    layer, before = point.layer, point.prevLayer
    if not layer or not before or before > layer or point.previous is None or point.previous >= point.stamp:
        raise ValueError
    low, _ = extrusion_index.window(index, curve, before)
    _, high = extrusion_index.window(index, curve, layer)
    if point.prevLine and point.line and point.prevLine < point.line:
        try:
            a = extrusion_index.between(index, curve, before, point.prevLine, 1)
            b = extrusion_index.between(index, curve, layer, point.line, 1)
            if a[0] <= b[2]:
                return (a[0], (a[1]+b[1])/2, b[2], "position")
        except ValueError:
            pass  # Counter, line offset, or layer mismatch.
    duration = index.layers[layer-1][2]
    if (duration and point.start and point.end and before == layer and
            point.start <= point.previous <= point.stamp <= point.end and
            point.end-point.start >= 8 and point.stamp-point.previous <= 4):
        fraction = ((point.previous+point.stamp)/2 - point.start)/(point.end-point.start)
        _, guess, _ = extrusion_index.between(index, curve, layer, duration*fraction, 2)
        # Acceleration, purging and thermal waits affect wall time. Keep
        # the whole layer as the uncertainty, even with a usable clock.
        return low, guess, high, "timing"
    return low, (low+high)/2, high, "layer"


def allocate(material, events, index):
    """Return ordered parts whose sum is exactly the declared slicer weight."""
    if not index or not material.grams or not 2 <= len(events) <= MAX_SOURCES:
        return []
    curve = next((c for c in index.curves if c.filament == material.filament), None)
    if not curve or not curve.verified:
        return []
    if curve.grams is not None and abs(curve.grams-material.grams) > max(.02, .03*material.grams):
        return []
    total = curve.points[-1][-1]
    edges = [(0, 0, 0, "single")]
    prior = None
    for point, _ in events[1:]:
        edge = boundary(index, curve, point)
        if edge[1] < edges[-1][1]:
            return []
        if prior and (point.layer == prior.layer or edge[0] < edges[-1][2]):
            if (edge[3] != "position" or edges[-1][3] != "position"
                    or point.prevLine < prior.line or edge[0] < edges[-1][2]):
                return []  # Same-layer change(s) with no independent bracket.
        edges.append(edge)
        prior = point
    edges.append((total, total, total, "single"))
    grams_per_unit = material.grams/total
    methods = ("single", "position", "timing", "layer")
    parts = []
    for i, (_, feed) in enumerate(events):
        left, right = edges[i], edges[i+1]
        method = max((left[3], right[3]), key=methods.index)
        parts.append(Portion(feed=feed, filament=material.filament, method=method,
                             low=max(0, right[0]-left[2])*grams_per_unit,
                             high=(right[2]-left[0])*grams_per_unit,
                             grams=(right[1]-left[1])*grams_per_unit))
    return parts


def split_run(db, idx, track, sha, plate, version, materials, layers, cache=None):
    if not track or track.partial or not materials:
        return
    keys = bindings(materials, track)
    repeats = defaultdict(set)
    for f in track.observed:
        repeats[keys.get(f.model_dump_json())].add(_roll(f))
    if not any(k and len(v) > 1 for k, v in repeats.items()):
        return
    if cache is not None:
        # Terminal observations are immutable. An operator can edit or undo
        # a manual roll without changing the set of distinct observed IDs.
        state = db.execute("""SELECT u.rowid,r.session,r.changes,
            (SELECT SUM(revision) FROM supply_notes WHERE print_id=r.print_id)
            FROM plate_usage u JOIN run_supply r ON r.print_id=?
            WHERE u.sha=? AND u.plate=? AND u.version=?""", (idx, sha, plate, version)).fetchone()
        if not state:
            return
        stamp = (sha, plate, version, layers, tuple(state), tuple(sorted(keys.items())),
                 tuple((m.filament, m.nozzle, m.grams) for m in materials))
        cached = cache.get(idx)
        if cached and cached[0] == stamp:
            track.split = [p.model_copy(deep=True) for p in cached[1]]
            return
    raw = db.execute("SELECT data FROM plate_usage WHERE sha=? AND plate=? AND version=?",
                     (sha, plate, version)).fetchone()
    if not raw:
        return
    index = extrusion_index.Index.model_validate_json(raw[0])
    if layers and layers != len(index.layers):
        return
    changes = defaultdict(list)
    for payload, timing, tag in db.execute("""SELECT e.payload,e.timing,n.tag FROM supply_events e
            LEFT JOIN supply_notes n USING(print_id,seq) WHERE e.print_id=? ORDER BY e.seq""", (idx,)):
        feed = annotate(payload, tag)
        target = keys.get(feed.model_dump_json())
        if not target or len(repeats[target]) < 2:
            continue
        rows = changes[target]
        if rows and _roll(rows[-1][1]) == _roll(feed):
            continue
        rows.append((Point.model_validate_json(timing), feed))
        if len(rows) > MAX_SOURCES:
            return
    for m in materials:
        try:
            parts = allocate(m, changes[m.filament], index)
            if len(track.split)+len(parts) <= MAX_SOURCES:
                track.split.extend(parts)
        except (ValueError, ArithmeticError, IndexError):
            pass  # A missing boundary affects only this material.
    if cache is not None and len(track.split) <= 32:
        # Never cache prices or costs. Bound both history depth and run size.
        if len(cache) >= 64 and idx not in cache:
            cache.pop(next(iter(cache)))
        cache[idx] = stamp, [p.model_copy(deep=True) for p in track.split]
