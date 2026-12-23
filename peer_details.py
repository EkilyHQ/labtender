"""Small, validated status fields for one directly paired host. No network/config nesting."""
import math
import re

import device_support
from replica_data import is_digest, require

METRICS = (
    "cpu temperature ram memoryAvailableMB memoryUsedMB memoryMB "
    "disk diskFreeGB diskUsedGB diskGB uptime"
).split()
COUNTS = "configured online offline issues disabled".split()
PHASE = {"pending", "syncing", "current", "offline", "unsupported",
         "space", "error", "verifying", "disabled"}
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")


def numeric(value, lo=0, hi=2**53):
    require(type(value) in (float, int) and lo <= value <= hi and math.isfinite(value))
    return value


def text(value, limit=160):
    require(isinstance(value, str) and len(value) <= limit and (not value or value.isprintable()))
    return value


def summary(value):
    result = {}
    for name in ("files", "size", "photos", "lastSync", "versions", "done", "total", "sampled", "available", "required"):
        if name in value:
            result[name] = numeric(value[name])
    for name in ("private", "recoverable", "damaged", "unavailable"):
        if name in value:
            result[name] = value[name] is True
    for name in ("studioVersion", "supplyVersion", "libraryVersion", "datasetDigest"):
        if name in value:
            require(is_digest(value[name]))
            result[name] = value[name]
    if "dataset" in value:
        result["dataset"] = value["dataset"] is True
    if "phase" in value:
        require(value["phase"] in PHASE)
        result["phase"] = value["phase"]
    if value.get("version"):
        require(is_digest(value["version"]))
        result["version"] = value["version"]
    return result


def project(data, node, rows=None):
    require(data["nodeId"] == node and data["schema"] == 1)
    require(VERSION.fullmatch(data["version"]))
    system = {}
    for k in METRICS:
        v = data["system"][k]
        if k == "temperature":
            system[k] = None if v is None else numeric(v, -100, 300)
        else:
            system[k] = numeric(v, 0, 100 if k in ("cpu", "ram", "disk") else 2**53)
    hardware = {k: text(data["hardware"][k]) if data["hardware"][k] else None
                for k in ("model", "os", "arch")}
    cores = data["hardware"]["cores"]
    hardware["cores"] = numeric(cores, 1, 65536) if cores else None
    updates = data["software"]
    require(updates["phase"] in {"checking", "available", "idle", "waiting", "preparing", "switching"})
    latest = updates.get("latest")
    require(latest is None or VERSION.fullmatch(latest))
    software = dict(phase=updates["phase"], supported=updates["supported"] is True,
                    checked=numeric(updates["checked"]), auto=updates["auto"] is True,
                    latest=latest, failed=updates["failed"] is True)
    counts = {k: numeric(data["devices"][k], 0, 65536) for k in COUNTS}
    if rows and any(map(device_support.retired, rows)):
        active = device_support.devices(rows)
        counts = device_support.counts(active, len(active) + counts["disabled"])
    return dict(schema=1, nodeId=node, name=text(data["name"]), locationName=text(data["locationName"]),
                studioName=text(data["studioName"]), role="shared", local=False, version=data["version"],
                updated=numeric(data["updated"]), system=system, hardware=hardware,
                devices=counts,
                tailscale=text(data["tailscale"] or "", 40), software=software,
                sync=summary(data["sync"]), receipt=summary(data["receipt"]))


def profile(node, updates, sync, receipt):
    latest = updates.get("latest")
    state = dict(phase=updates["phase"], checked=updates["checked"], auto=updates["auto"],
                 supported=updates["supported"], failed=bool(updates["failed"] or updates["error"]),
                 latest=latest["version"] if latest else None)
    return project(node | dict(schema=1, software=state, sync=sync, receipt=receipt), node["nodeId"])
