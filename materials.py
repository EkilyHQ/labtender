"""Persistent last observations. Raw RFID identifiers never leave the collector."""

import asyncio
import uuid
from fastapi import HTTPException
import hashlib
import json
import logging
import os
import re
import tempfile
import time

from device_templates import supports
from filament_catalog import COLORS


# Old inventories discarded alpha and all but the first swatch. Only
# unambiguous single colors are eligible for the fallback.
RGB_CODES = {}
for (profile, code), (_, _, colors) in COLORS.items():
    key = (profile, colors[0][:6])
    RGB_CODES[key] = code if len(colors) == 1 and key not in RGB_CODES else None


def short_code(profile, tray_name):
    if not isinstance(tray_name, str) or not tray_name:
        return None
    match = re.fullmatch(r"([A-Z0-9]{3})-([A-Z0-9]{2,3})", tray_name.upper())
    if match and "GF" + match[1] == profile:
        return match[2]
    return ""  # Conflicting or malformed label. Never guess from its RGB.


def color_fields(row):
    profile = row.get("profile")
    if not isinstance(profile, str):
        return {}
    profile = profile.upper()
    code = row.get("colorCode")
    source = "tray_id_name"
    if code is None:
        source = "rgb"
        code = RGB_CODES.get((profile, row.get("color")))
    entry = COLORS.get((profile, code))
    if not entry:
        return {}
    number, name, _ = entry
    return dict(colorNumber=number, colorName=name, colorSource=source)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def tray_color(tray, item):
    color = item.get("color") or ""
    if (
        not isinstance(color, str)
        or not re.fullmatch(r"[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", color)
        or color[6:] == "00"
    ):
        color = None
    else:
        color = color[:6].upper()
    profile = tray.get("tray_info_idx") or None
    return dict(color=color, profile=profile, colorCode=short_code(profile, tray.get("tray_id_name")))


def record(device, tray, item, stamp):
    if item["status"] != "loaded" or not item.get("type"):
        return None
    fields = tray_color(tray, item)
    profile, color = fields["profile"], fields["color"]
    name = tray.get("tray_sub_brands") or item["type"]
    key = None
    for field in ("tray_uuid", "tag_uid"):
        value = str(tray.get(field) or "").lower().replace("-", "")
        if (
            re.fullmatch("[0-9a-f]{8,64}", value)
            and value.strip("0")
            and value.strip("f")
        ):
            key = digest(field, value)
            break
    slot = item["label"]
    return dict(
        id=key or digest(device, slot, item["type"], name, profile, color),
        identified=bool(key),
        name=name,
        type=item["type"],
        **fields,
        slot=slot,
        deviceId=device,
        lastSeen=stamp,
        remaining=item["remaining"],
        remainingAt=stamp if item["remaining"] is not None else None,
    )


def ribbon_batch(device, physical=None):
    """IPP identifies a printer's ribbon slot, not an individual cartridge."""
    level = device.get("ribbon")
    stamp = device.get("updated")
    if (
        not device["online"]
        or not stamp
        or type(level) is not int
        or not 0 <= level <= 100
    ):
        return device, [], {}
    key = digest("ribbon", device["id"])
    row = dict(
        id=key,
        kind="ribbon",
        deviceId=device["id"],
        slot="色带",
        name="照片打印机色带",
        type="色带",
        lastSeen=stamp,
        remaining=level,
        remainingAt=stamp,
    )
    if physical:
        row["physical"] = physical
    return device, [row], {"色带": key}


def combine(old, new):
    result = new.copy()
    if new.get("kind") == "ribbon" and old.get("physical"):
        result.setdefault("physical", old["physical"])
    if (
        new.get("identified") and new.get("colorCode") is None
        and old.get("colorCode") and old.get("profile") == new.get("profile")
        and old.get("color") == new.get("color")
    ):
        result["colorCode"] = old["colorCode"]
    result["firstSeen"] = min(
        old.get("firstSeen", new["lastSeen"]), new.get("firstSeen", new["lastSeen"])
    )
    if old.get("remainingAt", 0) and (old["remainingAt"] > (new["remainingAt"] or 0)):
        result.update(
            remaining=old["remaining"],
            remainingAt=old["remainingAt"],
            remainingSource=old.get("remainingSource"),
        )
    return result


class Reports:
    """Updated under the printer lock. Keep short-lived observations between polls."""

    def __init__(self):
        self.pending = {}
        self.slots = {}
        self.current = {}

    def active_rolls(self, items):
        seen = set()
        for item in items:
            if not item.get("active") or item.get("status") != "loaded":
                continue
            label = item["label"]
            row = self.current.get(label)
            kind = str(item.get("type") or "").upper()
            rgb = tray_color({}, item)["color"]
            if rgb and kind:
                tag = ""
                if (row and row["identified"] and row["id"] == self.slots.get(label)
                        and row["color"] == rgb and row["type"].upper() == kind):
                    tag = row["id"]
                seen.add((kind[:64], rgb, tag))
        return seen

    def update(self, device, patch, data, items, stamp, model=None):
        ams = patch.get("ams") or {}
        external = "vir_slot" in patch or "vt_tray" in patch
        if "ams" not in ams and not external and "tray_exist_bits" not in ams:
            return
        raw = [
            t for u in (data.get("ams") or {}).get("ams", []) for t in u.get("tray", [])
        ]
        if supports(model, "noFeeder"):
            raw.clear()
        raw.extend(
            t
            for t in (data.get("vir_slot") or [data.get("vt_tray")])
            if t and (t.get("tray_type") or t.get("tray_info_idx"))
        )
        for item, t in zip(items, raw):
            label = item["label"]
            if label.startswith("外置"):
                if supports(model, "manualExternal"):
                    self.slots.pop(label, None)
                    continue
                if not external:
                    continue
            elif "ams" not in ams:
                if item["status"] == "empty":
                    self.slots.pop(label, None)
                continue
            row = record(device, t, item, stamp)
            if row:
                self.slots[label] = row["id"]
                self.current[label] = row
                prior = self.pending.get(row["id"], {})
                if row["remainingAt"] and (prior.get("remainingAt") or 0) > stamp:
                    prior = prior | dict(remainingAt=None)
                self.pending[row["id"]] = combine(prior, row)
            else:
                self.slots.pop(label, None)
        present = {item["label"] for item in items}
        self.slots = {
            label: key for label, key in self.slots.items() if label in present
        }

    def drain(self, online):
        pending, self.pending = self.pending, {}
        return list(pending.values()), dict(self.slots) if online else {}


class Inventory:
    def __init__(self, path):
        self.path = path
        self.rows = {}
        self.loaded = set()
        self.slot_observations = {}
        self.error = None
        self.dirty = False
        self.urgent = False
        self.saved = 0
        self.retry = 0
        self.blocked = False
        if path and path.exists():
            try:
                entries = json.loads(path.read_bytes())
                self.rows = {r["id"]: r for r in entries}
            except (OSError, ValueError, TypeError, KeyError):
                self.error = "无法读取历史记录，原文件已保留"
                self.blocked = True

    def collect(self, batches):
        locations = set()
        for device, observations, slots in batches:
            if device.get("online") and (observed := device.get("updated")):
                for item in device.get("materials", ()):
                    # No batch, disconnect and unknown readings never mean
                    # that a physical roll was unloaded.
                    label = item["label"]
                    if item.get("status") == "empty" and label not in slots:
                        self.slot_observations[device["id"], label] = (observed, None)
                    elif item.get("status") == "loaded" and label in slots:
                        self.slot_observations[device["id"], label] = (observed, slots[label])
            for observation in observations:
                r = observation.copy()
                if device.get("kind") == "3d" and "remainingSupported" in device:
                    r.update(
                        remainingSupported=device["remainingSupported"],
                        manualExternal=device.get(
                            "manualExternal",
                            supports(device["model"], "manualExternal"),
                        ),
                    )
                if (
                    not device.get(
                        "remainingSupported", supports(device["model"], "remaining")
                    )
                    and r.get("kind") != "ribbon"
                ):
                    r.update(remaining=None, remainingAt=None)
                key = r["id"]
                old = self.rows.get(key, {})
                r.update(device=device["name"], model=device["model"])
                if r["remainingAt"] and not r.get("remainingSource"):
                    r["remainingSource"] = device["name"]
                # Location and fill level have independent clocks. A report
                # from a capable reader can arrive after a newer sighting.
                if (old and old["lastSeen"] > time.time() >= r["lastSeen"]
                        and device.get("online") and slots.get(r["slot"]) == key):
                    # A verified slot observation after a local clock rollback
                    # supersedes a pre-correction location and sensor reading.
                    prior = old | dict(remainingAt=None) if r["remainingAt"] else old
                    latest = combine(prior, r)
                elif old and old["lastSeen"] >= r["lastSeen"]:
                    latest = combine(r, old)
                else:
                    latest = combine(old, r)
                if old == latest:
                    continue
                if any(
                    old.get(k) != v
                    for k, v in latest.items()
                    if k not in ("lastSeen", "remainingAt")
                ):
                    self.urgent = True
                self.rows[key] = latest
                self.dirty = True
            locations.update((key, device["id"], slot) for slot, key in slots.items())
        self.loaded = {
            r["id"]
            for r in self.rows.values()
            if (r["id"], r["deviceId"], r["slot"]) in locations
        }

    def cached_remaining(self, device_id, key, slot):
        row = self.rows.get(key)
        if (key in self.loaded and row and row.get("identified")
                and row["deviceId"] == device_id and row["slot"] == slot
                and row.get("remainingAt") is not None):
            return row.get("remaining")
        return None

    def bind_ribbons(self, identities):
        # Keep the original slot/price key. A later removal must not erase the
        # hardware identity of an observation made while still configured.
        for row in self.rows.values():
            if row.get("kind") != "ribbon" or row.get("physical"):
                continue
            if key := identities.get(row.get("deviceId")):
                row["physical"] = key
                self.dirty = self.urgent = True

    def response(self, configured=None):
        items, ribbons = [], []
        for k, r in self.rows.items():
            # Old untagged X2D external presets were never physical sightings.
            # Leave the private file intact and preserve previously identified spools.
            if (
                r.get("manualExternal", supports(r.get("model"), "manualExternal"))
                and r.get("slot", "").startswith("外置")
                and not r.get("identified")
                and r.get("remainingAt") is None
            ):
                continue
            target = ribbons if r.get("kind") == "ribbon" else items
            if target is ribbons and configured is not None:
                r = r | dict(removed=r.get("deviceId") not in configured)
            target.append(
                r
                | ({} if r.get("kind") == "ribbon" else color_fields(r))
                | dict(
                    loaded=k in self.loaded,
                    remainingSupported=(
                        r.get("kind") == "ribbon"
                        or (
                            r.get(
                                "remainingSupported",
                                supports(r.get("model"), "remaining"),
                            )
                            and not r.get("slot", "").startswith("外置")
                        )
                    ),
                )
            )
        return dict(error=self.error, items=items, ribbons=ribbons)

    def due(self):
        now = time.monotonic()
        return (
            self.path
            and self.dirty
            and not self.blocked
            and now >= self.retry
            and (self.urgent or now - self.saved >= 300)
        )

    def flush(self):
        if not self.path or not self.dirty or self.blocked:
            return
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, prefix=".materials-", delete=False
            ) as f:
                tmp = f.name
                json.dump(
                    list(self.rows.values()), f, ensure_ascii=False, allow_nan=False
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self.saved = time.monotonic()
            self.dirty = self.urgent = False
            self.error = None
        except (OSError, ValueError):
            logging.warning("Unable to persist materials")
            self.error = "暂时无法保存耗材记录，正在重试"
            self.retry = time.monotonic() + 30
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


class PriceBook:
    """Merge each spool independently. A cleared price retains its revision."""
    endpoint = "/manage/material-prices"
    purchase_endpoint = "/manage/material-purchases"

    def __init__(self, config, home, lock, persist):
        self.config, self.home = config, home
        self.lock, self.persist = lock, persist
        self.rows = dict(config.get("rollPriceLedger", {}))
        for key, price in config.get("materialPrices", {}).items():
            if re.fullmatch("[0-9a-f]{24}", key) and self.valid(price):
                # Legacy prices rank below any explicit edit, including a clear.
                self.rows.setdefault(key, [0, hashlib.sha256(str(price).encode()).hexdigest()[:32], price])
        for key, purchase in config.get("rollPurchases", {}).items():
            row = self.rows.get(key)
            if row and purchase[0] == row[1]:
                self.rows[key] = [*row, purchase[1:]]
        self.refresh_versions()

    @staticmethod
    def valid(value):
        return type(value) in (int, float) and 0 <= value <= 100000

    @staticmethod
    def digest(rows):
        return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def purchase_rate(total, grams):
        if type(grams) is not int or not 1 <= grams <= 100000:
            raise ValueError()
        if total is None:
            return None
        if type(total) not in (int, float) or not 0 <= total <= grams * 100:
            raise ValueError()
        return total * 1000 / grams

    def legacy_rows(self):
        return {key: row[:3] for key, row in self.rows.items()}

    def refresh_versions(self):
        self.version = self.digest(self.rows)
        self.legacy_version = self.digest(self.legacy_rows())

    def price(self, key):
        row = self.rows.get(key, [0, "", None])
        result = dict(revision=row[1], amount=row[2])
        if len(row) == 4:
            total, grams = row[3]
            result.update(rollPrice=total, netGrams=grams)
        return result

    def save(self, rows):
        if len(rows) > 10000:
            raise HTTPException(409, "价格记录已达上限")
        data = dict(rollPriceLedger={k: row[:3] for k, row in rows.items()},
                    rollPurchases={k: [row[1], *row[3]] for k, row in rows.items() if len(row) == 4},
                    materialPrices={k: r[2] for k,r in rows.items() if r[2] is not None})
        if self.home:
            self.persist(self.home / "config.json", self.config | data)
        self.config.update(data)
        self.rows = rows
        self.refresh_versions()

    def edit(self, key, amount, revision, purchase=None):
        clock, current = self.rows.get(key, [0, ""])[:2]
        if current != revision:
            raise HTTPException(409, "这卷的价格已更新，请重新核对")
        row = [max(clock + 1, time.time_ns() // 1000), uuid.uuid4().hex, amount]
        if purchase is not None:
            row.append(purchase)
        self.save(self.rows | {key: row})

    async def receive(self, room, peer, version, *, purchase=False):
        if (not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version)
                or version == (self.version if purchase else getattr(self, "legacy_version", self.version))
                or self.lock.locked()):
            return
        try:
            async with asyncio.timeout(3):
                endpoint = self.purchase_endpoint if purchase else self.endpoint
                raw = await room.file_request(peer, endpoint, 2 * 1024 * 1024 if purchase else 1024 * 1024)
            remote = json.loads(raw)
            if not isinstance(remote, dict) or len(remote) > 10000 or self.digest(remote) != version:
                return
            rows = self.rows.copy()
            for key, item in remote.items():
                if (not re.fullmatch("[0-9a-f]{24}", key) or not isinstance(item, list) or len(item) not in ((3, 4) if purchase else (3,))
                        or type(item[0]) is not int or not 0 <= item[0] < 2**53
                        or not isinstance(item[1], str) or not re.fullmatch("[0-9a-f]{32}", item[1])
                        or (item[2] is not None and not self.valid(item[2]))):
                    return
                if len(item) == 4:
                    if not isinstance(item[3], list) or len(item[3]) != 2 or self.purchase_rate(*item[3]) != item[2]:
                        return
                current = rows.get(key)
                if (current is None or item[:2] > current[:2]
                        or (item[:3] == current[:3] and len(item) > len(current))):
                    rows[key] = item
            # file_request rechecks pairing on return. Never wait behind a local edit.
            if rows != self.rows and not self.lock.locked():
                async with self.lock:
                    self.save(rows)
        except (HTTPException, OSError, TypeError, ValueError, RecursionError):
            # A price sync failure must not interrupt device telemetry.
            return
