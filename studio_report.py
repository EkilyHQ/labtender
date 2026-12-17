"""Read-only studio totals. One row per observed run, one analysis per archived plate."""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from collections import defaultdict
import hashlib
import json
import logging
import sqlite3
from collections import Counter
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

import mesh
import slice_stats
from diagnostics import decode_history, is_calibration

Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Amount = Annotated[float, Field(ge=0, le=10**8)]
Stamp = Annotated[float, Field(ge=0, le=10**11)]


class Part(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    grams: Amount | None = None
    seconds: Amount | None = None


class Color(BaseModel):
    model_config = Part.model_config
    rgb: Annotated[str, Field(pattern=r"^[0-9A-F]{6}$")]
    name: Annotated[str, Field(max_length=32)] | None = None
    grams: Amount


class Material(Part):
    rgb: Annotated[str, Field(pattern=r"^[A-F0-9]{6}$")] | None = None
    kind: Annotated[str, Field(max_length=64)]
    meters: Amount | None = None


class Breakdown(BaseModel):
    materials: list[Material] = Field(default_factory=list, max_length=32)
    model: Amount | None = None
    support: Amount | None = None
    model_config = Part.model_config
    flush: Part
    tower: Part
    colors: list[Color] = Field(default_factory=list, max_length=32)
    changes: Annotated[int, Field(ge=0, le=10**6)] | None = None


class Run(Part):
    rolls: list[tuple[Annotated[str, Field(max_length=64)], Annotated[str, Field(pattern=r"^[A-F0-9]{6}$")],
                      Annotated[str, Field(pattern=r"^(?:[a-f0-9]{24})?$")]]] = Field(default_factory=list, max_length=256)
    # Never send task names, file paths, serials or the rest of the slice.
    physical: Hash | None = None
    connection: Hash
    job: Hash | None = None
    title: Hash
    plate: Hash | None = None
    first: Stamp
    ended: Stamp
    state: Literal["FINISH", "FAILED", "CANCELLED"]
    detail: Breakdown | None = None
    pending: bool = False


class Printer(BaseModel):
    model_config = Part.model_config
    name: Annotated[str, Field(max_length=128)]
    site: Annotated[str, Field(max_length=128)]
    physical: Hash | None = None


class Source(BaseModel):
    printers: dict[Hash, Printer] = Field(default_factory=dict, max_length=1024)
    model_config = Part.model_config
    rows: list[Run]
    incomplete: bool


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _total(number):
    if type(number) in (int, float) and 0 < number <= 10**8:
        return number


def local(history, identities, printers=None):
    """No ZIP reads here. Enqueue missing results for the existing idle worker."""
    with history.lock:
        db = history.connection()
        rows = db.execute("""SELECT p.id,p.device,p.identity,p.task,p.first,p.ended,p.state,
                         p.errors,p.slice,f.sha FROM prints p
                         LEFT JOIN print_files f ON f.print_id=p.id
                         WHERE p.open=0 AND p.format IS NULL AND p.ended IS NOT NULL
                         AND p.state IN ('FINISH','CANCELLED','CANCELED','FAILED')
                         ORDER BY p.id DESC""").fetchall()
        rolls = defaultdict(list)
        for idx, kind, rgb, tag in db.execute("SELECT print_id,kind,rgb,tag FROM run_rolls"):
            rolls[idx].append((kind, rgb, tag))
        cache = {(r[0], r[1]): r[2] for r in db.execute(
            "SELECT sha,plate,data FROM plate_stats WHERE version=?", (slice_stats.VERSION,))}
    runs = []
    incomplete = history.error
    missing = {}
    for row in rows:
        if is_calibration(row["task"]):
            continue
        try:
            state = row["state"]
            info = {}
            # A damaged slice or diagnostics record must not erase observed machine time.
            try:
                if state == "FINISH":
                    raw = json.loads(row["slice"] or "{}")
                    if not isinstance(raw, dict):
                        raise ValueError
                    info = raw
                else:
                    item = dict(state=state, errors=json.loads(row["errors"] or "[]"))
                    decode_history(item)
                    state = item["state"]
            except (ValueError, TypeError, RecursionError):
                incomplete = True
            if state == "CANCELED":
                state = "CANCELLED"
            plate, sha = info.get("plate"), row["sha"]
            data = key = None
            pending = False
            if sha and type(plate) is int and 1 <= plate <= 9999:
                key = _digest(f"{sha}/{plate}")
                if (sha, plate) not in cache:
                    missing[sha, plate] = None
                    pending = True
                else:
                    stored = cache[sha, plate]
                    if stored != "null":
                        try:
                            data = Breakdown.model_validate_json(stored)
                        except ValueError:
                            incomplete = True
            runs.append(Run(
                physical=identities.get(row["device"]), connection=_digest(row["device"]),
                job=_digest(row["identity"]) if row["identity"] else None,
                title=_digest(row["task"].casefold().removesuffix(".gcode.3mf")),
                first=row["first"], ended=row["ended"], state=state, plate=key,
                grams=_total(info.get("grams")), seconds=_total(info.get("seconds")),
                detail=data, pending=pending, rolls=rolls[row["id"]][:256] if len(rolls[row["id"]]) <= 256 else [],
            ))
        except (ValueError, TypeError, AttributeError, OverflowError):
            incomplete = True
    if missing:
        with history.lock:
            history.stats_pending.update(missing)
    return Source(rows=runs, incomplete=incomplete, printers=printers or {})


def warm_next(history):
    """At most one BLOB and one pass per idle tick. Never hold the DB lock to parse."""
    try:
        with history.lock:
            if not history.stats_pending:
                return
            sha, plate = next(iter(history.stats_pending))
            db = history.connection()
            file = db.execute("""SELECT content FROM slice_files WHERE sha=?
                            AND NOT EXISTS (SELECT 1 FROM plate_stats
                            WHERE sha=? AND plate=? AND version=?)""",
                              (sha, sha, plate, slice_stats.VERSION)).fetchone()
            if not file:
                history.stats_pending.pop((sha, plate))
                return
        try:
            parts = Breakdown.model_validate(slice_stats.analyze(file[0], sha, plate))
            data = parts.model_dump_json()
        except Exception as exc:
            # Negative cache for malformed, ambiguous or unsupported toolpaths.
            logging.getLogger("uvicorn.error").info("Plate statistics skipped: %s", type(exc).__name__)
            data = "null"
        with history.lock, history.connection() as db:
            db.execute("""INSERT OR REPLACE INTO plate_stats(sha,plate,version,data)
                          SELECT ?,?,?,? WHERE EXISTS (SELECT 1 FROM slice_files WHERE sha=?)""",
                       (sha, plate, slice_stats.VERSION, data, sha))
            history.stats_pending.pop((sha, plate), None)
    except sqlite3.Error:
        logging.getLogger("uvicorn.error").warning("Could not cache plate statistics")


def _same(a, b):
    # A repeated job may reuse both the file and printer task ID. Require a
    # matching physical device and overlapping observations from distinct feeds.
    if a.plate and b.plate and a.plate != b.plate:
        return False
    if a.job and b.job:
        return a.job == b.job
    return a.title == b.title or (a.plate and a.plate == b.plate)


def _merge(a, b):
    state = "CANCELLED" if "CANCELLED" in (a.state, b.state) else (
        "FAILED" if "FAILED" in (a.state, b.state) else "FINISH")
    return a.model_copy(update=dict(
        rolls=list(set(a.rolls + b.rolls)), first=min(a.first, b.first), ended=max(a.ended, b.ended), state=state,
        plate=a.plate or b.plate, job=a.job or b.job,
        grams=a.grams or b.grams, seconds=a.seconds or b.seconds,
        detail=a.detail or b.detail, pending=not (a.detail or b.detail) and (a.pending or b.pending),
    ))


def distinct(sources):
    """Do not deduplicate by filename, local device ID, or archive hash alone."""
    runs = [(r, (host, r.connection)) for host, source in enumerate(sources) for r in source.rows]
    runs.sort(key=lambda pair: pair[0].first)
    grouped = []
    last = {}
    for r, origin in runs:
        machine = r.physical or origin
        prior = last.get(machine)
        if prior is not None and origin not in prior[1]:
            other = prior[0]
            if (0 < other.first <= r.first < other.ended and r.ended > r.first and _same(other, r)):
                prior[0] = _merge(other, r)
                prior[1].add(origin)
                continue
        last[machine] = [r, {origin}, machine]
        grouped.append(last[machine])
    return grouped


def _metric(rows, field):
    """Use a common denominator for a stack. Unresolved weight/time stays separate."""
    known = [r for r in rows if getattr(r, field)]
    total = sum(getattr(r, field) for r in known)
    flush = tower = covered = count = unknown = 0
    # Sum unresolved plates directly. Subtracting two floating totals can
    # invent a tiny "unknown" segment when every plate has a breakdown.
    for r in known:
        value = getattr(r, field)
        a = getattr(r.detail.flush, field) if r.detail else None
        b = getattr(r.detail.tower, field) if r.detail else None
        if a is None or b is None or a + b > value:
            unknown += value
            continue
        flush += a
        tower += b
        covered += value
        count += 1
    return dict(total=total if known else None, known=len(known), covered=count,
                flush=flush if count else None, tower=tower if count else None,
                other=max(0, covered - flush - tower) if count else None,
                unknown=unknown if known else None)


def _palette(rows):
    # Some shades have different commercial names, even within one RGB value.
    weights = Counter()
    names = {}
    covered = 0
    for r in rows:
        if not r.detail or not r.detail.colors or not r.grams:
            continue
        colors = r.detail.colors
        if abs(sum(c.grams for c in colors) - r.grams) > 0.01 * len(colors) + 0.005:
            continue
        covered += 1
        for color in colors:
            weights[color.rgb] += color.grams
            if color.name:
                names.setdefault(color.rgb, set()).add(color.name)
    top = []
    for rgb, grams in weights.most_common(5):
        options = names.get(rgb, set())
        name = next(iter(options)) if len(options) == 1 else "#" + rgb
        top.append(dict(rgb=rgb, name=name, grams=grams))
    return dict(known=covered, count=len(weights), top=top)


def summarize(grouped, since):
    finished, events = [], []
    recorded = elapsed = longest = duplicates = unverified = 0
    states = Counter()
    for r, origins, machine in grouped:
        if r.ended < since:
            continue
        duplicates += len(origins) - 1
        unverified += r.physical is None
        states[r.state] += 1
        if r.state == "FINISH":
            finished.append(r)
        if r.ended > r.first > 0:
            recorded += 1
            elapsed += r.ended - r.first
            if r.state == "FINISH":
                longest = max(longest, r.ended - r.first)
            events.extend(((r.first, machine, 1), (r.ended, machine, -1)))
    active = Counter()
    parallel = occupied = previous = 0
    for at, machine, delta in sorted(events, key=lambda e: e[0]):
        if active:
            occupied += at - previous
        if len(active) > 1:
            parallel += at - previous
        active[machine] += delta
        if not active[machine]:
            del active[machine]
        previous = at
    changes = [r.detail.changes for r in finished if r.detail and r.detail.changes is not None]
    return dict(
        finished=len(finished), cancelled=states["CANCELLED"], failed=states["FAILED"],
        pending=sum(r.pending for r in finished), duplicates=duplicates, unverified=unverified,
        recorded=recorded, elapsed=elapsed or None, longest=longest or None,
        parallel=parallel if recorded else None, occupied=occupied or None,
        changes=sum(changes) if changes else None, changeCoverage=len(changes),
        grams=_metric(finished, "grams"), seconds=_metric(finished, "seconds"),
        palette=_palette(finished),
    )


def combine(sources, month, week, prices=None, offset=480, now=None):
    runs = distinct(sources)
    now = now or time.time()
    fleet = {}
    for index, source in enumerate(sources):
        for key, printer in source.printers.items():
            fleet.setdefault(printer.physical or (index, key), printer)
    for r, _, key in runs:
        fleet.setdefault(key, Printer(name="设备 " + r.connection[:6], site="地点未知"))
    return {k: dict(summarize(runs, cutoff), extra=insights(runs, fleet, cutoff, now, prices or {}, offset))
            for k, cutoff in (("all", 0), ("month", month), ("week", week))}


async def report(history, identities, room, month, week, printers=None, prices=None, offset=480):
    # Request local projections only. Older or unreachable nodes are not zeros.
    links = list(room.links.items()) if room else []
    peers = [(pk, link) for pk, link in links if room.connected(pk)]
    limit = asyncio.Semaphore(3)

    async def remote(pk):
        async with limit:
            try:
                async with asyncio.timeout(3):
                    raw = await room.file_request(pk, mesh.REPORT, 8 * 1024**2, query="v=2")
                    return await asyncio.to_thread(Source.model_validate_json, raw)
            except (OSError, ValueError, TypeError, HTTPException, TimeoutError):
                return None

    try:
        own = await asyncio.to_thread(local, history, identities, printers)
    except sqlite3.Error:
        own = None
    sources = [own] if own else []
    async with asyncio.TaskGroup() as group:
        requests = [group.create_task(remote(pk)) for pk, _ in peers]
    for (pk, link), job in zip(peers, requests):
        peer = job.result()
        if peer and room.links.get(pk) is link and room.connected(pk):
            sources.append(peer)
    periods = await asyncio.to_thread(combine, sources, month, week, prices, offset)
    return dict(periods=periods, hosts=len(sources), offline=len(links) - len(peers),
                unavailable=len(peers) + 1 - len(sources),
                incomplete=own is None or any(s.incomplete for s in sources))

def _union(intervals):
    merged = []
    for a, b in sorted(intervals):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([a, b])
    return merged


def insights(runs, fleet, since, now, prices, offset):
    # Plates belong to their completion period. Calendar metrics clip to the window.
    start = since or min((r.first for r, _, _ in runs if 0 < r.first < r.ended <= now), default=now)
    spans = defaultdict(list)
    jobs = defaultdict(list)
    done = []
    for r, _, key in runs:
        if not start <= r.ended <= now:
            continue
        jobs[key].append(r)
        if r.state == "FINISH":
            done.append(r)
        if 0 < r.first < r.ended and r.ended > start:
            spans[key].append((max(start, r.first), r.ended))
    daily, changes = Counter(), Counter()
    ranks = []
    tz = timezone(timedelta(minutes=offset))
    for key, printer in fleet.items():
        merged = _union(spans[key])
        night = 0
        for a, b in merged:
            changes[a] += 1
            changes[b] -= 1
            # Bound work on damaged peer records.
            if b - a > 366 * 86400:
                continue
            while a < b:
                day = datetime.fromtimestamp(a, tz)
                midnight = day.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                end = min(b, midnight + 86400)
                daily[day.date().isoformat()] += end - a
                night += max(0, min(end, midnight + 21600) - a)
                a = end
        completed = [r for r in jobs[key] if r.state == "FINISH"]
        weighed = [r.grams for r in completed if r.grams]
        seconds = sum(b-a for a,b in merged) or None
        ranks.append(dict(name=printer.name, site=printer.site, finished=len(completed),
                          count=len(jobs[key]), seconds=seconds, grams=sum(weighed) or None,
                          weighed=len(weighed), timed=len(spans[key]), night=night if merged else None,
                          longest=max((b-a for a,b in merged), default=None)))
    ranks.sort(key=lambda row: (-row["finished"], -(row["seconds"] or 0), row["name"]))
    active = peak = together = parallel = 0
    full_start = pair_start = None
    for t, delta in sorted(changes.items()):
        active += delta
        peak = max(peak, active)
        if active >= 2:
            pair_start = pair_start or t
            if active == len(fleet):
                full_start = full_start or t
        if active < len(fleet) and full_start:
            together = max(together, t-full_start)
            full_start = None
        if active < 2 and pair_start:
            parallel = max(parallel, t-pair_start)
            pair_start = None
    streak = best = 0
    last = None
    for date in sorted(daily):
        day = datetime.fromisoformat(date)
        streak = streak + 1 if last and day-last == timedelta(days=1) else 1
        best = max(best, streak)
        last = day
    durations = [r.ended-r.first for r in done if 0 < r.first < r.ended]
    matched = [r for r in done if r.seconds and 0 < r.first < r.ended]
    actual = sum(r.ended-r.first for r in matched)
    expected = sum(r.seconds for r in matched)
    repeats = Counter(r.plate for r in done if r.plate)
    palette, materials, components = [], Counter(), Counter()
    priced = Counter()
    lengths, multi = [], []
    split = 0
    for r in done:
        d = r.detail
        if not d:
            continue
        if d.materials and all(m.meters for m in d.materials):
            lengths.append(sum(m.meters for m in d.materials))
        if not r.grams:
            continue
        if d.materials and all(m.grams for m in d.materials) and abs(sum(m.grams for m in d.materials)-r.grams) <= .01*len(d.materials)+.005:
            for m in d.materials:
                materials[m.kind] += m.grams
                # Prices belong to a tagged physical spool, never a profile or slot.
                tags = {tag for kind, rgb, tag in r.rolls if (kind, rgb) == (m.kind, m.rgb)}
                if len(tags) == 1 and (tag := next(iter(tags))) and tag in prices and sum(
                        (f.kind, f.rgb) == (m.kind, m.rgb) for f in d.materials) == 1:
                    priced[tag] += m.grams
        if d.colors and abs(sum(c.grams for c in d.colors)-r.grams) <= .01*len(d.colors)+.005:
            palette.append(len({c.rgb for c in d.colors}))
            if palette[-1] > 1:
                multi.append(r)
        parts = dict(model=d.model, support=d.support, flush=d.flush.grams, tower=d.tower.grams)
        if None not in parts.values() and sum(parts.values()) <= r.grams:
            components.update(parts)
            components["other"] += r.grams-sum(parts.values())
            split += 1
    tax = {}
    for field in ("grams", "seconds"):
        m = _metric(multi, field)
        tax[field] = dict(count=m["covered"], value=m["flush"]+m["tower"] if m["covered"] else None)
    return dict(ranks=ranks, start=start, end=now, days=dict(sorted(daily.items())), streak=best,
                simultaneous=together if len(fleet)>1 and all(spans.values()) else None,
                peak=peak, parallel=parallel if peak else None, average=sum(durations)/len(durations) if durations else None,
                timed=len(durations), matched=len(matched), actual=actual, expected=expected,
                repeat=max(repeats.values(), default=None), colors=max(palette, default=None),
                multicolor=len(multi), tax=tax, components=dict(components), split=split,
                materials=dict(materials.most_common()), meters=sum(lengths) if lengths else None,
                lengthCount=len(lengths), priced=sum(priced.values()),
                cost=sum(prices[k]*g/1000 for k,g in priced.items()) if priced else None)
