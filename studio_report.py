"""Read-only studio totals. One row per observed run, one analysis per archived plate."""

import asyncio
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


class Breakdown(BaseModel):
    model_config = Part.model_config
    flush: Part
    tower: Part
    colors: list[Color] = Field(default_factory=list, max_length=32)
    changes: Annotated[int, Field(ge=0, le=10**6)] | None = None


class Run(Part):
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


class Source(BaseModel):
    model_config = Part.model_config
    rows: list[Run]
    incomplete: bool


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _total(number):
    if type(number) in (int, float) and 0 < number <= 10**8:
        return number


def local(history, identities):
    """No ZIP reads here. Enqueue missing results for the existing idle worker."""
    with history.lock:
        db = history.connection()
        rows = db.execute("""SELECT p.device,p.identity,p.task,p.first,p.ended,p.state,
                         p.errors,p.slice,f.sha FROM prints p
                         LEFT JOIN print_files f ON f.print_id=p.id
                         WHERE p.open=0 AND p.format IS NULL AND p.ended IS NOT NULL
                         AND p.state IN ('FINISH','CANCELLED','CANCELED','FAILED')
                         ORDER BY p.id DESC""").fetchall()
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
                detail=data, pending=pending,
            ))
        except (ValueError, TypeError, AttributeError, OverflowError):
            incomplete = True
    if missing:
        with history.lock:
            history.stats_pending.update(missing)
    return Source(rows=runs, incomplete=incomplete)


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
        first=min(a.first, b.first), ended=max(a.ended, b.ended), state=state,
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


def combine(sources, month, week):
    runs = distinct(sources)
    return {k: summarize(runs, cutoff)
            for k, cutoff in (("all", 0), ("month", month), ("week", week))}


async def report(history, identities, room, month, week):
    # Request local projections only. Older or unreachable nodes are not zeros.
    links = list(room.links.items()) if room else []
    peers = [(pk, link) for pk, link in links if room.connected(pk)]
    limit = asyncio.Semaphore(3)

    async def remote(pk):
        async with limit:
            try:
                async with asyncio.timeout(3):
                    raw = await room.file_request(pk, mesh.REPORT, 8 * 1024**2)
                    return await asyncio.to_thread(Source.model_validate_json, raw)
            except (OSError, ValueError, TypeError, HTTPException, TimeoutError):
                return None

    try:
        own = await asyncio.to_thread(local, history, identities)
    except sqlite3.Error:
        own = None
    sources = [own] if own else []
    async with asyncio.TaskGroup() as group:
        requests = [group.create_task(remote(pk)) for pk, _ in peers]
    for (pk, link), job in zip(peers, requests):
        peer = job.result()
        if peer and room.links.get(pk) is link and room.connected(pk):
            sources.append(peer)
    periods = await asyncio.to_thread(combine, sources, month, week)
    return dict(periods=periods, hosts=len(sources), offline=len(links) - len(peers),
                unavailable=len(peers) + 1 - len(sources),
                incomplete=own is None or any(s.incomplete for s in sources))
