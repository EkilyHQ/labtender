"""Manager-only supply records. Keep hardware readings immutable and operator notes distinct."""
import asyncio
import hashlib
import json
import re
import sqlite3
from collections import defaultdict

from fastapi import HTTPException, Request

import feed_tracker as ft
import materials
import mesh
import shared_devices
import slice_stats
import studio_report as sr
from device_support import configured
from diagnostics import is_calibration

FEEDS = "/manage/history-links/{record}/feeds"
TAG = re.compile(r"[0-9a-f]{24}")


class WeightBook(materials.PriceBook):
    """Independent per-roll clocks for declared initial net grams; clearing is replicated."""
    endpoint = "/manage/roll-weights"

    def __init__(self, config, home, lock, persist):
        self.config, self.home, self.lock, self.persist = config, home, lock, persist
        self.rows = dict(config.get("rollWeightLedger", {}))
        self.version = self.digest(self.rows)

    @staticmethod
    def valid(v):
        return (isinstance(v, dict) and v.keys() == {"label", "grams"}
                and isinstance(v["label"], str) and bool(re.fullmatch(r"[A-Z0-9_-]{0,32}", v["label"]))
                and type(v["grams"]) in (int, float) and 0 < v["grams"] <= 100000)

    @staticmethod
    def correct(key, value):
        return not value["label"] or key == materials.digest("manual-roll", value["label"])

    def save(self, rows):
        if len(rows) > 4096 or any(v and not self.correct(k, v) for k, (_, _, v) in rows.items()):
            raise HTTPException(409, "卷编号或数量有误")
        data = dict(rollWeightLedger=rows)
        if self.home:
            self.persist(self.home / "config.json", self.config | data)
        self.config.update(data)
        self.rows = rows
        self.version = self.digest(rows)

    def change(self, body):
        if set(body) != {"id", "revision", "label", "grams"}:
            raise HTTPException(422)
        key, label = body["id"], body["label"]
        if not isinstance(label, str) or not isinstance(key, str):
            raise HTTPException(422)
        label = label.strip().upper()
        if label:
            key = key or materials.digest("manual-roll", label)
        value = dict(grams=body["grams"], label=label)
        if (not TAG.fullmatch(key) or not self.correct(key, value)
                or (value["grams"] is not None and not self.valid(value))):
            raise HTTPException(422, "请核对独立卷编号和初始净重")
        prior = self.price(key)
        if not prior["amount"] and body["grams"] is None:
            raise HTTPException(409, "卷重已经清除")
        if (prior["revision"] != body["revision"] or
                prior["amount"] and prior["amount"]["label"] != label):
            raise HTTPException(409, "同编号的卷已登记或发生变更，请刷新核对")
        self.edit(key, value if value["grams"] is not None else None, body["revision"])
        return dict(id=key, revision=self.price(key)["revision"])

    def public(self):
        return {key: dict(**v, revision=revision) for key, (_, revision, v) in self.rows.items() if v}


def usage(sources, rolls):
    """Deduplicated completed runs only. This is never a printer's remaining %."""
    totals = defaultdict(lambda: [0., 0., 0., 0])
    omitted = 0
    for run, _, _ in sr.distinct(sources):
        if run.state != "FINISH" or not run.supply:
            continue
        if not sr._balanced(run):
            omitted += 1
            continue
        parts = ft.portions(run.detail.materials, run.supply)
        if abs(sum(p.grams for p in parts if p.feed.tag)-sum(m.grams for m in run.detail.materials)) > 1e-6:
            omitted += 1
        for key in {p.feed.tag for p in parts if p.feed.tag in rolls}:
            total = totals[key]
            low, high = ft.weighted_range(parts, lambda p: int(p.feed.tag == key))
            total[0] += sum(p.grams for p in parts if p.feed.tag == key)
            total[1] += low
            total[2] += high
            total[3] += 1
    for key, roll in rolls.items():
        amount, low, high, jobs = totals[key]
        initial = roll["grams"]
        roll.update(consumed=amount, count=jobs, remaining=max(0, initial-amount),
                    low=max(0, initial-high), high=max(0, initial-low), exceeded=amount > initial)
    return dict(rolls=rolls, omitted=omitted)


def record_info(db, idx, device):
    row = db.execute("""SELECT p.task,p.state,p.first,p.open,p.slice,f.sha,p.layers
                        FROM prints p LEFT JOIN print_files f ON p.id=f.print_id
                        WHERE p.id=? AND p.device=? AND p.format IS NULL""", (idx, device)).fetchone()
    if not row or is_calibration(row[0]):
        raise HTTPException(404, "没有对应的打印记录")
    return row


def revision(db, idx, row):
    # Bind edits to the exact run and previous operator decisions, including undo.
    notes = list(map(tuple, db.execute("""SELECT seq,tag,revision FROM supply_notes
                                        WHERE print_id=? ORDER BY seq""", (idx,))))
    return hashlib.sha256(json.dumps([idx, list(row), notes]).encode()).hexdigest()


def read(history, idx, device, after, prices):
    with history.lock:
        db = history.connection()
        row = record_info(db, idx, device)
        raw = json.loads(row["slice"] or "{}")
        plate = raw.get("plate")
        tracked = db.execute("SELECT partial,selection FROM run_supply WHERE print_id=?", (idx,)).fetchone()
        stats = db.execute("""SELECT data FROM plate_stats WHERE sha=? AND plate=? AND
            (version=? OR (version=2 AND ?=1)) ORDER BY version DESC LIMIT 1""",
            (row["sha"], plate, slice_stats.VERSION, int(not tracked and slice_stats.VERSION == 3))).fetchone()
        detail = sr.Breakdown.model_validate_json(stats[0]) if stats and stats[0] != "null" else None
        planned = detail.materials if detail else []
        info = dict(record=idx, device=device, tracked=bool(tracked), finished=row["state"] == "FINISH",
                    planned=planned, revision=revision(db, idx, row), selected=[], events=[], parts=[],
                    legacy=[], partial=False, more=False, verified=False)
        info["balanced"] = not row["open"] and sr.balanced(planned, sr._total(raw.get("grams")))
        if not tracked:
            info["legacy"] = [dict(kind=kind, rgb=rgb, tag=tag, inferred=bool(mark))
                for kind, rgb, tag, mark in db.execute("""SELECT r.kind,r.rgb,r.tag,i.print_id FROM run_rolls r
                    LEFT JOIN inferred_rolls i USING(print_id,kind,rgb,tag) WHERE r.print_id=? LIMIT 256""", (idx,))]
            return info
        info["partial"] = bool(tracked["partial"])
        events = db.execute("""SELECT e.seq,e.payload,e.timing,n.tag FROM supply_events e
            LEFT JOIN supply_notes n USING(print_id,seq) WHERE e.print_id=? AND e.seq>? ORDER BY seq LIMIT 101""",
            (idx, after)).fetchall()
        info["more"] = len(events) > 100
        prior = db.execute("""SELECT e.payload,n.tag FROM supply_events e
            LEFT JOIN supply_notes n USING(print_id,seq) WHERE e.print_id=? AND e.seq=?""",
            (idx, after)).fetchone() if after else None
        last = ft.annotate(*prior) if prior else None
        current = ft.load(db, idx).get(idx)
        if tracked["selection"]:
            sel = json.loads(tracked["selection"])
            info["selected"] = [ft.Feed.model_validate(v) for v in sel["items"]]
            info["verified"] = bool(current and current.selected)
        matches = ft.bindings(planned, current) if current else {}
        for seq, payload, timing, assigned in events[:100]:
            feed = ft.annotate(payload, assigned)
            matched = matches.get(feed.model_dump_json())
            transition = None
            if last:
                prior_id = matches.get(last.model_dump_json())
                if last.nozzle != feed.nozzle:
                    transition = "nozzle"
                elif matched and prior_id:
                    if matched != prior_id:
                        transition = "material"
                    elif (last.tag and feed.tag and last.tag != feed.tag):
                        transition = "refill"
                    elif last.slot != feed.slot:
                        transition = "slot"
            info["events"].append(dict(seq=seq, feed=feed, point=ft.Point.model_validate_json(timing),
                                       manual=bool(assigned), matched=matched, transition=transition))
            last = feed
        if current:
            info["partial"] = current.partial
            if info["finished"] and sr.balanced(planned, sr._total(raw.get("grams"))):
                ft.split_run(db, idx, current, row["sha"], plate, slice_stats.VERSION, planned,
                             row["layers"], history.split_cache)
                for p in ft.cost_portions(planned, current):
                    rate = prices.get(p.feed.tag)
                    info["parts"].append(dict(**p.model_dump(), inferred=current.partial, price=rate,
                        cost=rate*p.grams/1000 if rate is not None else None))
        return info


def assign(history, idx, device, data, weights, valid):
    if (set(data) != {"revision", "seq", "tag", "confirm"} or data["confirm"] is not True
            or type(data["seq"]) is not int or not 1 <= data["seq"] <= ft.MAX_CHANGES
            or not isinstance(data["tag"], str)):
        raise HTTPException(422)
    key = data["tag"]
    with history.lock, history.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = record_info(db, idx, device)
        if row["open"] or row["state"] != "FINISH" or data["revision"] != revision(db, idx, row):
            raise HTTPException(409, "供料记录已更新或打印尚未完成")
        saved = db.execute("SELECT payload FROM supply_events WHERE print_id=? AND seq=?",
                           (idx, data["seq"])).fetchone()
        if not saved or ft.Feed.model_validate_json(saved[0]).tag:
            raise HTTPException(409, "只能补充未识别卷号的供料记录")
        if key and not weights.public().get(key, {}).get("label"):
            raise HTTPException(409, "该卷尚未同步，请先登记无标签卷并稍后重试")
        if not valid():
            raise HTTPException(403)
        db.execute("""INSERT INTO supply_notes VALUES (?,?,?,1)
                      ON CONFLICT(print_id,seq) DO UPDATE SET tag=excluded.tag,revision=revision+1""",
                   (idx, data["seq"], key))
        return dict(saved=True, revision=revision(db, idx, row))


def estimate(info, prices):
    if not info["finished"]:
        return None
    if info["tracked"]:
        parts = [p["cost"] for p in info["parts"]]
    else:
        parts = []
        for m in info["planned"]:
            tags = {r["tag"] for r in info["legacy"] if (r["kind"], r["rgb"]) == (m.kind, m.rgb)}
            unique = sum((other.kind, other.rgb) == (m.kind, m.rgb) for other in info["planned"]) == 1
            rate = prices.get(next(iter(tags))) if unique and len(tags) == 1 else None
            parts.append(rate * m.grams / 1000 if rate is not None else None)
    known = [v for v in parts if v is not None]
    if known:
        result = dict(amount=sum(known), partial=len(known) != len(parts))
        if info["tracked"]:
            if any(p.get("inferred") for p in info["parts"]):
                result["inferred"] = True
            if len({p["filament"] for p in info["parts"]}) < len(info["planned"]):
                result["partial"] = True
        return result


def estimates(history, device, ids, prices):
    result = {}
    if prices:
        for idx in ids:
            try:
                info = read(history, idx, device, 0, prices)
                if info["balanced"] and (value := estimate(info, prices)):
                    result[idx] = value
            except (HTTPException, sqlite3.Error, TypeError, ValueError, KeyError, ArithmeticError):
                continue
    return result


def install(admin, room, history, config, weights):
    def owner(req):
        if req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        return room.plugins.owner(req)

    def studio(req, record):
        if record < 1 << 48:
            return
        c = getattr(room, "center", None)
        if not c or not c.ready():
            raise HTTPException(404)
        c.local(req)
        return c.catalog

    @admin.get("/manage/history-links/costs")
    async def costs(req: Request, device: str, ids: str):
        key = owner(req)
        if not re.fullmatch(r"[1-9][0-9]{0,18}(?:,[1-9][0-9]{0,18}){0,9}", ids):
            raise HTTPException(422)
        records = set(map(int, ids.split(",")))
        if max(records) >= 2**63:
            raise HTTPException(422)
        prices = config.get("materialPrices", {})
        if catalog := studio(req, max(records)):
            result = {}
            for idx in records:
                info = catalog.supply(idx, device, 0, prices)
                if info["balanced"] and (value := estimate(info, prices)):
                    result[idx] = value
        else:
            result = await asyncio.to_thread(estimates, history, device, records, prices)
        if owner(req) != key:
            raise HTTPException(403)
        return result

    @admin.get(FEEDS)
    async def supply(req: Request, record: int, device: str, after: int = 0):
        key = owner(req)
        if not 0 < record < 2**63 or not 0 <= after <= ft.MAX_CHANGES:
            raise HTTPException(422)
        if catalog := studio(req, record):
            return catalog.supply(record, device, after, config.get("materialPrices", {}))
        try:
            result = await asyncio.to_thread(read, history, record, device, after, config.get("materialPrices", {}))
        except (sqlite3.Error, TypeError, KeyError, ValueError, RecursionError):
            raise HTTPException(503, "暂时无法读取供料记录") from None
        if owner(req) != key:
            raise HTTPException(403)
        return result

    @admin.post(FEEDS)
    async def note(req: Request, record: int, device: str):
        key = owner(req)
        if not 0 < record < 2**63:
            raise HTTPException(422)
        data = await mesh.settings_body(req, limit=1024)
        if catalog := studio(req, record):
            if owner(req) != key:
                raise HTTPException(403)
            return await catalog.correct(record, device, data, weights)
        c = getattr(room, "center", None)
        if c and c.ready() and c.catalog.resolve(room.identity["nodeId"], device, record):
            raise HTTPException(409, "该记录已归入工作室，请从工作室历史重新打开")
        return await asyncio.to_thread(assign, history, record, device, data, weights, lambda: owner(req) == key)

    @admin.get(weights.endpoint)
    async def catalog(req: Request, totals: bool = False, label: str = "", spool: str = ""):
        if owner(req) != ("local",):
            return weights.rows
        # A removed registration keeps its revision. An explicit lookup lets
        # the user register that same roll again without losing ordering.
        if label or spool:
            if label:
                if spool or not re.fullmatch(r"[A-Z0-9_-]{1,32}", label):
                    raise HTTPException(422)
                spool = materials.digest("manual-roll", label)
            if not TAG.fullmatch(spool):
                raise HTTPException(422)
            entry = weights.price(spool)
            return dict(id=spool, revision=entry["revision"], registered=entry["amount"] is not None)
        items = weights.public()
        if not totals or not items:
            return dict(rolls=items, omitted=0)
        ids = {d["id"]: key for d in configured(config) if (key := shared_devices.fingerprint(d))}
        sources, status = await sr.sources_for(history, ids, room)
        return {**await asyncio.to_thread(usage, sources, items), **status}

    @admin.post(weights.endpoint)
    async def edit(req: Request):
        if owner(req) != ("local",):
            raise HTTPException(403)
        data = await mesh.settings_body(req, limit=1024)
        async with weights.lock:
            try:
                return weights.change(data)
            except OSError:
                raise HTTPException(503, "未能保存卷重") from None
