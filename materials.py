"""Persistent last observations. Raw RFID identifiers never leave the collector."""

import hashlib
import json
import logging
import os
import re
import tempfile
import time

from device_templates import supports


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def record(device, tray, item, stamp):
    if item["status"] != "loaded" or not item.get("type"):
        return None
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
        color=color,
        profile=profile,
        slot=slot,
        deviceId=device,
        lastSeen=stamp,
        remaining=item["remaining"],
        remainingAt=stamp if item["remaining"] is not None else None,
    )


def ribbon_batch(device):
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
    return device, [row], {"色带": key}


def combine(old, new):
    result = new.copy()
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
                self.pending[row["id"]] = combine(self.pending.get(row["id"], {}), row)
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
        self.error = None
        self.dirty = False
        self.urgent = False
        self.saved = 0
        self.retry = 0
        self.blocked = False
        if path and path.exists():
            try:
                entries = json.loads(path.read_text())
                self.rows = {r["id"]: r for r in entries}
            except (OSError, ValueError, TypeError, KeyError):
                self.error = "无法读取历史记录，原文件已保留"
                self.blocked = True

    def collect(self, batches):
        locations = set()
        for device, observations, slots in batches:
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
                if old and old["lastSeen"] >= r["lastSeen"]:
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

    def response(self):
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
            target.append(
                r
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
                mode="w", dir=self.path.parent, prefix=".materials-", delete=False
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
