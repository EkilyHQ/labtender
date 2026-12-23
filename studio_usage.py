"""Account once per physical run. Operator edits refer to immutable feed events."""
from collections import defaultdict
import re

import feed_tracker as ft
import studio_members as sm
from studio_plans import require
import studio_report as report

STALE = "供料记录已更新，请刷新后核对"
LOCKED = "只能补充已结束任务中未识别卷号的供料记录"


def key(group, history, seq):
    return sm.digest([group, "usage", history, seq])


def capture(db):
    """An open run can still refine its time brackets. Publish settled events only."""
    out = []
    rows = db.execute("""SELECT e.print_id,e.seq,e.payload,e.timing FROM supply_events e
                         JOIN prints p ON p.id=e.print_id WHERE p.open=0 AND p.format IS NULL
                         ORDER BY e.print_id,e.seq""")
    for record, seq, payload, timing in rows:
        try:
            feed = ft.Feed.model_validate_json(payload).model_dump()
            point = ft.Point.model_validate_json(timing).model_dump()
        except (ValueError, TypeError):
            continue
        out.append((record, seq, feed, point))
    return out


class Projection:
    """Derived from a single certified revision, shared by history, totals and costs."""
    def __init__(self, records, details=None):
        self.records = records
        self.details = details or {}
        self.feeds = defaultdict(dict)
        self.notes = {}
        self.assignments = {}
        for r in records.values():
            if r["deleted"]:
                continue
            v = r["value"]
            if r["type"] == "usage":
                self.feeds[v["history"]][v["seq"]] = r
            elif r["type"] == "correction":
                item = v["event"]
                k = (v["history"], item["seq"])
                if self.notes.get(k, {}).get("revision", 0) < item["revision"]:
                    self.notes[k] = item
            elif r["type"] == "assignment":
                self.assignments[v["event"]] = v
        self.cache = {}

    def events(self, source):
        result = []
        for seq, rec in sorted(self.feeds[source["id"]].items()):
            v = rec["value"]
            feed = ft.Feed.model_validate(v["feed"])
            note = self.notes.get((source["id"], seq))
            change = self.assignments.get(rec["id"])
            tag = note["tag"] if note else ""
            if change:
                tag = change["tag"]
            manual = not feed.tag and bool(tag)
            if manual:
                feed.tag = tag
            result.append(dict(seq=seq, feed=feed, point=ft.Point.model_validate(v["point"]),
                               manual=manual, event=rec["id"]))
        return result

    def layer(self, entry):
        from studio_catalog import published
        if entry["id"] in self.cache:
            return self.cache[entry["id"]]
        runs, candidates, evidence = [], [], []
        conflict = bool(entry.get("review"))
        for uid in entry["observations"]:
            src = self.records[uid]
            value = src["value"]
            evidence.append((uid, src["revision"]))
            current = report.Run.model_validate_json(sm.canonical(value["stat"])) if value.get("stat") else None
            if current and not current.detail:
                meta = value["row"].get("slice") or {}
                detail = self.details.get((meta.get("sha256"), meta.get("plate")))
                if detail:
                    current.detail = report.Breakdown.model_validate(detail)
                    current.pending = False
            info = self.events(src)
            for item in info:
                note = self.notes.get((uid, item["seq"]))
                change = self.assignments.get(item["event"])
                if note and change and change["note"] != note["revision"]:
                    conflict = True
                evidence.append((item["event"], note, change))
            complete = len(info) == value.get("feedCount", 0)
            if current:
                if current.supply and not complete:
                    current.supply.partial = True
                if current.supply and info and complete:
                    # Keep raw positive RFID unchanged. An assignment on an
                    # untagged observation can also be explicitly undone.
                    feeds = {r["feed"].model_dump_json(): r["feed"] for r in info}
                    if len(feeds) > ft.MAX_SOURCES:
                        current.supply = ft.Track(partial=True)
                    elif any(item["event"] in self.assignments for item in info):
                        changed = list(feeds.values())
                        if not current.supply.partial or current.supply.observed:
                            current.supply.observed = changed
                            # Reuse a split only when all of its original
                            # observations are still present. Never guess mass.
                            if any(p.feed not in changed for p in current.supply.split):
                                current.supply.split = []
                runs.append(current)
            if info:
                candidates.append((not complete, not current or not current.supply or current.supply.partial,
                                   -len(info), published(src), info))
        chosen = min(candidates)[-1] if candidates else []
        run = runs[0] if runs else None
        if len(runs) > 1:
            for other in runs[1:]:
                run = report._merge(run, other)
            run.supply = ft.union([r.supply for r in runs])
            # Contradictory measurements for a single slot are not two
            # debits. Keep the raw observations and withhold allocation.
            single = [r.supply.observed[0] for r in runs if r.supply and not r.supply.partial
                      and len(r.supply.observed) == 1]
            if len({f.tag for f in single if f.tag}) > 1:
                conflict = True
        if run and conflict:
            run.supply = ft.Track(partial=True)
        result = (run, chosen, sm.digest(evidence), conflict)
        self.cache[entry["id"]] = result
        return result

    def detail(self, entry, number, device, after, prices):
        run, events, revision, conflict = self.layer(entry)
        track = run.supply if run else None
        planned = run.detail.materials if run and run.detail else []
        info = dict(record=number, device=device, tracked=bool(track or events),
                    finished=bool(run and run.state == "FINISH"), revision=revision,
                    selected=track.selected if track else [], events=[], parts=[], planned=planned,
                    balanced=bool(run and report._balanced(run)), verified=bool(track and track.selected),
                    partial=bool(track and track.partial), more=False, conflict=conflict, legacy=[])
        if run and not track:
            info["legacy"] = [dict(kind=t, rgb=c, tag=k, inferred=bool(run.inferred)) for t, c, k in run.rolls]
        matches = ft.bindings(planned, track) if track else {}
        last = prior = None
        for row in events:
            feed = row["feed"]
            linked = matches.get(feed.model_dump_json())
            transition = None
            if last:
                if last.nozzle != feed.nozzle:
                    transition = "nozzle"
                elif linked and prior:
                    if linked != prior:
                        transition = "material"
                    elif last.tag and feed.tag and last.tag != feed.tag:
                        transition = "refill"
                    elif last.slot != feed.slot:
                        transition = "slot"
            last, prior = feed, linked
            if row["seq"] > after:
                if len(info["events"]) == 100:
                    info["more"] = True
                    break
                info["events"].append(dict(row, matched=linked, transition=transition))
        if track and info["finished"] and info["balanced"] and not conflict:
            for p in ft.cost_portions(planned, track):
                rate = prices.get(p.feed.tag)
                info["parts"].append(dict(**p.model_dump(), inferred=track.partial, price=rate,
                                          cost=rate*p.grams/1000 if rate is not None else None))
        return info


def correct(index, cmd):
    """One compare-and-swap includes every observer, prior note and correction."""
    from studio_catalog import coalesce
    data = cmd["data"]
    require(set(data) == {"run", "event", "revision", "tag", "confirm", "seq"}
            and data["confirm"] is True and type(data["seq"]) is int
            and re.fullmatch(r"(?:[0-9a-f]{24})?", data["tag"]))
    records = index.records
    runs = coalesce(r for r in records.values() if r["type"] == "history" and not r["deleted"])
    entry = next((r for r in runs if r["id"] == data["run"]), None)
    require(entry and entry["value"]["status"] == "finished", STALE)
    p = Projection(records)
    run, events, revision, conflict = p.layer(entry)
    require(revision == data["revision"] and not conflict, STALE)
    event = next((v for v in events if v["seq"] == data["seq"]), None)
    require(event and event["event"] == data["event"] and run and run.state == "FINISH", STALE)
    original = records[event["event"]]["value"]
    require(not original["feed"]["tag"], LOCKED)
    note = p.notes.get((original["history"], event["seq"]), {})
    uid = sm.digest([index.group, "assignment", cmd["by"], cmd["op"]])
    change = dict(id=uid, type="assignment", value=dict(data, note=note.get("revision", 0)), scope="studio",
                  revision=1, number=index.slot*512, deleted=False, files=[], source=cmd["by"], author=cmd["by"],
                  received=cmd["at"], observed=cmd["at"])
    index.records = records | {uid: change}
    return dict(saved=True, revision=Projection(index.records).layer(entry)[2])
