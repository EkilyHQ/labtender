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

import extrusion_index
import feed_tracker
import file_folders
import mesh
import slice_stats
import view_cache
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
    filament: feed_tracker.Filament | None = None
    nozzle: feed_tracker.Nozzle | None = None
    rgb: Annotated[str, Field(pattern=r"^[A-F0-9]{6}$")] | None = None
    kind: Annotated[str, Field(max_length=64)]
    meters: Amount | None = None


class Breakdown(BaseModel):
    extrusion: extrusion_index.Index | None = None
    materials: list[Material] = Field(default_factory=list, max_length=32)
    model: Amount | None = None
    support: Amount | None = None
    model_config = Part.model_config
    flush: Part
    tower: Part
    colors: list[Color] = Field(default_factory=list, max_length=32)
    changes: Annotated[int, Field(ge=0, le=10**6)] | None = None


class Run(Part):
    supply: feed_tracker.Track | None = None
    inferred: int = Field(ge=0, le=256, default=0)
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
    """Project metadata and derived results. Never parse an archive on a read."""
    with history.lock:
        db = history.connection()
        rows = db.execute("""SELECT p.id,p.device,p.identity,p.task,p.first,p.ended,p.state,p.layers,
                         p.errors,p.slice,f.sha FROM prints p
                         LEFT JOIN print_files f ON f.print_id=p.id
                         WHERE p.open=0 AND p.format IS NULL AND p.ended IS NOT NULL
                         AND p.state IN ('FINISH','CANCELLED','CANCELED','FAILED')
                         ORDER BY p.id DESC""").fetchall()
        tracks = feed_tracker.load(db)
        hidden = file_folders.trashed_files(db)
        inferred = dict(db.execute("SELECT print_id,count(*) FROM inferred_rolls GROUP BY print_id"))
        rolls = defaultdict(list)
        for idx, kind, rgb, tag in db.execute("SELECT print_id,kind,rgb,tag FROM run_rolls"):
            rolls[idx].append((kind, rgb, tag))
        # v2 has accurate historical weights and timing but no physical nozzle
        # or filament ID. Only reuse it for runs predating supply tracking.
        prior = {(r[0], r[1]): r[2] for r in db.execute(
            "SELECT sha,plate,data FROM plate_stats WHERE version=2")} if slice_stats.VERSION == 3 else {}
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
                stored = cache.get((sha, plate))
                if stored is None and row["id"] not in tracks:
                    stored = prior.get((sha, plate))
                if stored is None:
                    if sha not in hidden:
                        missing[sha, plate] = None
                        pending = True
                else:
                    if stored != "null":
                        try:
                            data = Breakdown.model_validate_json(stored)
                        except ValueError:
                            incomplete = True
            track = tracks.get(row["id"])
            if track and data and len(track.observed) > 1:
                try:
                    with history.lock:
                        feed_tracker.split_run(history.connection(), row["id"], track, sha, plate,
                                               slice_stats.VERSION, data.materials, row["layers"], history.split_cache)
                except (ValueError, TypeError, ArithmeticError, RecursionError):
                    incomplete = True
            runs.append(Run(
                physical=identities.get(row["device"]), connection=_digest(row["device"]),
                job=_digest(row["identity"]) if row["identity"] else None,
                title=_digest(row["task"].casefold().removesuffix(".gcode.3mf")),
                first=row["first"], ended=row["ended"], state=state, plate=key,
                grams=_total(info.get("grams")), seconds=_total(info.get("seconds")),
                detail=data, pending=pending, supply=track,
                inferred=min(256, inferred.get(row["id"], 0)),
                rolls=rolls[row["id"]] if row["id"] not in tracks and len(rolls[row["id"]]) <= 256 else [],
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
            if db.execute("SELECT 1 FROM slice_files WHERE sha=?", (sha,)).fetchone():
                data = extrusion_index.save(db, (sha, plate, slice_stats.VERSION), data)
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
    # Prefer a result containing physical nozzle IDs when paired with an older collector.
    detail = a.detail or b.detail
    if b.detail and any(m.filament and m.nozzle for m in b.detail.materials):
        detail = b.detail
    return a.model_copy(update=dict(
        inferred=max(a.inferred, b.inferred),
        rolls=list(set(a.rolls + b.rolls)), first=min(a.first, b.first), ended=max(a.ended, b.ended), state=state,
        plate=a.plate or b.plate, job=a.job or b.job,
        grams=a.grams or b.grams, seconds=a.seconds or b.seconds,
        detail=detail, pending=not (a.detail or b.detail) and (a.pending or b.pending),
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
                prior[3].append(r.supply)
                continue
        last[machine] = [r, {origin}, machine, [r.supply]]
        grouped.append(last[machine])
    for group in grouped:
        observers = group.pop()
        if len(observers) > 1:
            # _merge returns a new projection. The source records stay unchanged.
            group[0].supply = feed_tracker.union(observers)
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


def balanced(materials, grams):
    return bool(grams and materials and all(m.grams for m in materials) and
                abs(sum(m.grams for m in materials)-grams) <= .01*len(materials)+.005)


def _balanced(run):
    return balanced(run.detail.materials if run.detail else [], run.grams)


def _colors(run):
    if not run.detail or not run.grams:
        return [], False
    if run.supply:
        if not _balanced(run):
            return [], False
        parts = feed_tracker.portions(run.detail.materials, run.supply)
        colors = [Color(rgb=p.feed.rgb, name=(p.feed.name or "")[:32] or None, grams=p.grams)
                  for p in parts if p.feed.rgb and p.grams > 0]
        return colors, abs(sum(c.grams for c in colors) - sum(m.grams for m in run.detail.materials)) < 1e-6
    colors = run.detail.colors
    if not colors or abs(sum(c.grams for c in colors) - run.grams) > 0.01 * len(colors) + 0.005:
        return [], False
    return colors, True


def _palette(rows):
    # Some shades have different commercial names, even within one RGB value.
    weights = Counter()
    names = {}
    covered = 0
    for r in rows:
        colors, complete = _colors(r)
        covered += int(complete)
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
        pending=sum(r.pending for r in finished), unlinked=sum(r.plate is None for r in finished),
        duplicates=duplicates, unverified=unverified,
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


async def read_source(room, pk, mode, limit):
    async def receive(previous):
        async with limit, asyncio.timeout(22 if mode else 3):
            current = pk in getattr(getattr(room, "plugins", None), "center_peers", ())
            kwargs = dict(compact=True, previous=previous) if mode else {}
            raw = await room.file_request(pk, mesh.REPORT, 8 * 1024**2,
                                          query="v=3" if current else "v=2", **kwargs)
            data = await asyncio.to_thread(Source.model_validate_json, raw)
            if mode and data.incomplete:
                raise ValueError("Incomplete report source")
            return raw if mode else data
    try:
        if not mode:
            return await receive(None), None
        view = await room.views.read(pk, "report", receive, 45, mode)
        return (await asyncio.to_thread(Source.model_validate_json, view.record.data)
                if view.record else None), view
    except (OSError, ValueError, TypeError, HTTPException):
        return None, None

async def sources_for(history, identities, room, printers=None, *, mode=None):
    # Cache each peer's validated projection, not totals or host-specific prices.
    links = list(room.links.items()) if room else []
    peers = [(pk, link) for pk, link in links if room.connected(pk) or (mode and room.can_snapshot(pk))]
    limit = asyncio.Semaphore(3)

    async with asyncio.TaskGroup() as group:
        requests = [group.create_task(read_source(room, pk, mode, limit)) for pk, _ in peers]
        try:
            own = await asyncio.to_thread(local, history, identities, printers)
        except sqlite3.Error:
            own = None
    connected = {pk for pk, link in links if room.links.get(pk) is link and
                 (room.replica_target(pk) if mode else room.connected(pk))}
    sources = [own] if own else []
    origins = [getattr(room, "identity", {}).get("nodeId")] if own else []
    views = []
    missing = 0
    unavailable = int(own is None)
    for (pk, link), job in zip(peers, requests):
        peer, view = job.result()
        if room.links.get(pk) is not link or (mode and not room.can_snapshot(pk)):
            continue
        online = pk in connected
        if view:
            views.append(view)
        if peer and (online or view):
            sources.append(peer)
            origins.append(link.get("node"))
        else:
            if online and not (view and view.refreshing):
                unavailable += 1
            # An authenticated printer list can arrive long before the first
            # report. Its absent contribution cannot establish a zero total.
            if (mode and not (view and view.denied) and
                    any(d.get("kind") == "3d" for d in room.views.devices(pk)[1] or [])):
                missing += 1
    if (center := getattr(room, "center", None)) and center.ready():
        studio = center.catalog.reports()
        seen, by_source = set(), set()
        for record in center.catalog.records("history"):
            v = record["value"]
            if stat := v.get("stat"):
                seen.add((v["physical"], stat["first"], stat["title"]))
                by_source.add((center.log.cards[v["origin"]]["node"], stat["connection"],
                               stat["first"], stat["title"]))
        if seen:
            # A retired printer has no live physical mapping. Its own
            # legacy row is still the same observation. Another member's
            # similarly named printer may be an entirely different run.
            sources = [source.model_copy(update={"rows": [
                r for r in source.rows if (r.physical, r.first, r.title) not in seen and
                (node, r.connection, r.first, r.title) not in by_source]})
                       for node, source in zip(origins, sources)]
            sources.append(studio)
    status = dict(hosts=len(sources), offline=len(links) - len(connected),
                  unavailable=unavailable, incomplete=own is None or any(s.incomplete for s in sources))
    if mode:
        status["sync"] = view_cache.summary(views)
        if missing:
            status["sync"]["missingReports"] = missing
    return sources, status


async def report(history, identities, room, month, week, printers=None, prices=None, offset=480, *, mode=None):
    sources, status = await sources_for(history, identities, room, printers, mode=mode)
    periods = await asyncio.to_thread(combine, sources, month, week, prices, offset)
    return dict(periods=periods, **status)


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
    inferred_cost = 0
    resolved_grams = tagged = legacy_priced = 0
    uncertain_cost = lower_delta = upper_delta = 0
    splits = ambiguous = 0
    tracked = sum(bool(r.supply) for r in done)
    partial = sum(bool(r.supply and r.supply.partial) for r in done)
    tracked_grams = sum(r.grams or 0 for r in done if r.supply)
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
        if _balanced(r):
            if r.supply:
                parts = feed_tracker.cost_portions(d.materials, r.supply)
                splits += int(bool(r.supply.split))
                ambiguous += int(any(p.method == "unsplit" for p in parts))
                for p in parts:
                    source = p.feed
                    if r.supply.partial:
                        if source.tag in prices:
                            priced[source.tag] += p.grams
                            inferred_cost += p.grams * prices[source.tag] / 1000
                        continue
                    if source.kind:
                        materials[source.kind] += p.grams
                    if source.kind and source.rgb:
                        resolved_grams += p.grams
                    if source.tag:
                        tagged += p.grams
                        if source.tag in prices:
                            priced[source.tag] += p.grams
                if any(p.high > p.low for p in parts):
                    def rate(p):
                        return prices.get(p.feed.tag, 0)/1000 if p.feed.tag else 0
                    low, high = feed_tracker.weighted_range(parts, rate)
                    subtotal = sum(p.grams * rate(p) for p in parts)
                    lower_delta += max(0, subtotal-low)
                    upper_delta += max(0, high-subtotal)
                    uncertain_cost += int(high-low > 1e-9)
            for m in ([] if r.supply else d.materials):
                materials[m.kind] += m.grams
                # Preserve historical associations, including operator-approved
                # inferences. Never apply these heuristics to a tracked run.
                tags = {tag for kind, rgb, tag in r.rolls if (kind, rgb) == (m.kind, m.rgb)}
                if len(tags) == 1 and (tag := next(iter(tags))) and tag in prices and sum(
                        (f.kind, f.rgb) == (m.kind, m.rgb) for f in d.materials) == 1:
                    priced[tag] += m.grams
                    legacy_priced += m.grams
        colors, complete = _colors(r)
        if complete:
            palette.append(len({c.rgb for c in colors}))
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
    cost = sum(prices[k]*g/1000 for k,g in priced.items()) if priced else None
    return dict(ranks=ranks, start=start, end=now, days=dict(sorted(daily.items())), streak=best,
                simultaneous=together if len(fleet)>1 and all(spans.values()) else None,
                peak=peak, parallel=parallel if peak else None, average=sum(durations)/len(durations) if durations else None,
                timed=len(durations), matched=len(matched), actual=actual, expected=expected,
                repeat=max(repeats.values(), default=None), colors=max(palette, default=None),
                multicolor=len(multi), tax=tax, components=dict(components), split=split,
                materials=dict(materials.most_common()), meters=sum(lengths) if lengths else None,
                supply=dict(inferredCost=inferred_cost, tracked=tracked, legacy=len(done)-tracked, partial=partial,
                            inferred=sum(r.inferred for r in done if not r.supply), legacyPriced=legacy_priced,
                            tagged=tagged, resolved=resolved_grams, grams=tracked_grams,
                            splits=splits, unsplit=ambiguous,
                            costLow=max(0, cost-lower_delta) if uncertain_cost else None,
                            costHigh=cost+upper_delta if uncertain_cost else None),
                lengthCount=len(lengths), priced=sum(priced.values()),
                cost=cost)
