"""Bounded CPU benchmark and per-route runtime estimates for the host scheduler.

Only scalar scores travel with an advertisement. Timings are local to the
coordinator. No model, job ID, file digest or peer credentials go in this file.
"""
import asyncio
import hashlib
import json
import math
import os
import platform
import re
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import lru_cache
from pathlib import Path

MIB = 1024 * 1024
PROFILE_VERSION = 1
MAX_SERIES = 384
FIELDS = ("single", "multi", "ai")
SERIES = re.compile(r"[0-9a-f]{32}/[a-z0-9-]{1,40}/(?:local|lan|tailscale|relay)/[0-3]")


@lru_cache(maxsize=1)
def machine_class():
    # Never use architecture alone: Apple Silicon is also ARM.
    if platform.system() == "Linux":
        try:
            if b"raspberry pi" in Path("/proc/device-tree/model").read_bytes().lower():
                return "board"
        except OSError:
            if platform.machine().lower().startswith(("arm", "aarch")):
                return "board"
    return "workstation" if sys.maxsize > 2**32 else "other"


def public(value):
    if (isinstance(value, dict) and type(value.get("version")) is int and value["version"] == PROFILE_VERSION
            and all(type(value.get(k)) is int and 1 <= value[k] <= 1000 for k in FIELDS)):
        return dict(version=PROFILE_VERSION, **{k: value[k] for k in FIELDS})


def _rate(op, seconds=0.065):
    start = time.perf_counter()
    count = 0
    while True:
        op()
        count += 1
        elapsed = time.perf_counter() - start
        if elapsed >= seconds:
            return count / elapsed


def benchmark():
    """Synthetic, bounded work. No photos, CLI, GPU probing or user archives."""
    text = b"G1 X30.517 Y80.151 E0.02014 F1800\n" * 512
    pattern = re.compile(rb"([XYEF])([-+0-9.]+)")
    packed = zlib.compress(text * 16)
    vector = tuple((i % 17 - 8) / 8 for i in range(512))
    weights = vector[::-1]

    def unpack():
        hashlib.sha256(zlib.decompress(packed)).digest()

    def points(value, reference):
        return max(1, min(1000, round(1000 * value / reference)))

    # Hold reference rates constant across machines. The AI kernel measures
    # Python CPU dot products, the operation used by our linear classifier.
    single = _rate(lambda: pattern.findall(text))
    ai = _rate(lambda: sum(a * b for a, b in zip(vector, weights)))
    threads = min(os.cpu_count() or 1, 4)
    with ThreadPoolExecutor(max_workers=threads) as pool:
        start = time.perf_counter()
        counts = list(pool.map(lambda _: _rate(unpack), range(threads)))
        multi = sum(counts) * min(1, 0.065 / max(0.001, time.perf_counter() - start))
    return dict(version=PROFILE_VERSION, single=points(single, 8500),
                multi=points(multi, 32000), ai=points(ai, 115000))


def _series(node, provider, transport, size):
    bucket = sum(size >= limit for limit in (256 * 1024, 2 * MIB, 12 * MIB))
    return f"{node}/{provider}/{transport}/{bucket}"


def _valid(row):
    return (isinstance(row, dict) and set(row) == {"seconds", "upload", "download", "size", "samples"}
            and type(row["samples"]) is int and 0 < row["samples"] <= 1000000
            and all(type(row[k]) in (float, int) and 0 <= row[k] <= bound
                    for k, bound in (("size", 64 * MIB), ("seconds", 3600),
                                     ("upload", 3600), ("download", 3600))))


class Profile:
    def __init__(self, path, persist):
        self.path, self.persist = path, persist
        self.scores = None
        self.series = {}
        self.day = ""
        self.completed = 0
        self.measured_at = 0
        self.measuring = False
        self.warning = False
        self.lock = asyncio.Lock()
        if path and path.is_file():
            try:
                doc = json.loads(path.read_bytes())
                if not isinstance(doc, dict):
                    raise ValueError
                if doc.get("machine") == self.machine():
                    self.scores = public(doc.get("scores"))
                    stamp = doc.get("measuredAt")
                    if self.scores and type(stamp) is int and 0 < stamp < 10**11:
                        self.measured_at = stamp
                    self.series = {k: v for k, v in doc["series"].items()
                                   if SERIES.fullmatch(k) and _valid(v)}
                    if len(self.series) > MAX_SERIES:
                        self.series.clear()
                if (doc.get("day") == date.today().isoformat() and type(doc.get("completed")) is int
                        and 0 <= doc["completed"] < 10**8):
                    self.day, self.completed = doc["day"], doc["completed"]
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                self.warning = True

    @staticmethod
    def machine():
        return [PROFILE_VERSION, platform.machine(), os.cpu_count()]

    @property
    def today(self):
        return self.completed if self.day == date.today().isoformat() else 0

    async def save(self):
        if not self.path:
            return
        async with self.lock:
            doc = dict(machine=self.machine(), scores=self.scores, measuredAt=self.measured_at, series=self.series.copy(),
                       day=self.day, completed=self.completed)
            try:
                await asyncio.to_thread(self.persist, self.path, doc)
                self.warning = False
            except OSError:
                self.warning = True  # A failed telemetry write cannot invalidate a result.

    async def measure(self, idle):
        if self.measuring or not idle():
            return False
        self.measuring = True
        try:
            work = asyncio.create_task(asyncio.to_thread(benchmark))
            try:
                result = await asyncio.shield(work)
            except asyncio.CancelledError:
                await work
                raise
            # A host may already have completed remote tasks before becoming
            # idle for the first time. Keep those route observations.
            self.scores = result
            self.measured_at = int(time.time())
            await self.save()
            return True
        finally:
            self.measuring = False

    async def complete(self, node=None, provider=None, transport=None, size=0,
                       seconds=0, upload=0, download=0):
        self.completed = self.today + 1
        self.day = date.today().isoformat()
        if node:
            key = _series(node, provider, transport, size)
            sample = dict(seconds=seconds, upload=upload, download=download, size=size, samples=1)
            if SERIES.fullmatch(key) and _valid(sample):
                prior = self.series.pop(key, None)
                if prior:
                    for k in ("seconds", "upload", "download", "size"):
                        sample[k] = 0.7 * prior[k] + 0.3 * sample[k]
                    sample["samples"] = min(1000000, prior["samples"] + 1)
                if len(self.series) >= MAX_SERIES:
                    del self.series[next(iter(self.series))]
                self.series[key] = sample
        await self.save()

    def estimate(self, row, size, points, seconds_per_mb, queue=0):
        """Predict wall seconds, using local observations only on matching routes."""
        route = row["transport"]
        sample = self.series.get(_series(row["node"], row["provider"], route, size))
        mib = size / MIB
        base = {"local": 0, "lan": .08, "tailscale": .35, "relay": .35}[route]
        rate = {"local": math.inf, "lan": 30, "tailscale": 4, "relay": 4}[route]
        upload = base + mib / rate
        download = base + (mib if row["capability"] == "slice" else .01) / rate
        # Even a tiny STL starts a full slicer process. Unlike plate parsing,
        # mesh preparation can benefit from additional CPU threads.
        startup = 4 if row["capability"] == "slice" else .035
        parallel = math.sqrt(min(16, row["compute"]["cores"]) / 8) if row["capability"] == "slice" else 1
        seconds = (startup + seconds_per_mb * mib) * 800 / max(20, points) / parallel
        if sample:
            ratio = min(4, max(.25, size / max(1, sample["size"])))
            # Keep startup and response latency in small requests.
            scale = .25 + .75 * ratio
            weight = min(.95, sample["samples"] / (sample["samples"] + .4))
            seconds = seconds * (1 - weight) + sample["seconds"] * scale * weight
            upload = upload * (1 - weight) + sample["upload"] * scale * weight
            download = download * (1 - weight) + sample["download"] * weight
        if route == "relay":
            # A relay buffers the upload before forwarding it to the next hop.
            upload += row["relays"] * (base + mib / rate)
            download += row["relays"] * base
        return dict(queue=round(queue, 3), upload=round(upload, 3),
                    compute=round(seconds, 3), download=round(download, 3),
                    total=round(queue + upload + seconds + download, 3),
                    samples=sample["samples"] if sample else 0)
