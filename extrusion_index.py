"""Sparse cumulative extrusion curves. No XY positions or G-code are shared."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import json
import math

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_BYTES = 1024 * 1024
MAX_POINTS = 16000
MAX_LAYERS = 10000


class Series(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    filament: int = Field(ge=1, le=32)
    grams: float | None = Field(default=None, ge=0, le=10**6)
    verified: bool
    # Layer (1-based), physical G-code line, elapsed nominal motion ms in
    # that layer, cumulative extruded micrometres for this filament.
    points: list[list[int]] = Field(min_length=1, max_length=MAX_POINTS)


class Index(BaseModel):
    model_config = Series.model_config
    layers: list[list[int]] = Field(min_length=1, max_length=MAX_LAYERS)
    curves: list[Series] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def check(self):
        end = 0
        for first, line, ms in self.layers:
            if not end < first <= line <= 10**8 or not 0 <= ms <= 10**9:
                raise ValueError("invalid layer bounds")
            end = line
        if (len({c.filament for c in self.curves}) != len(self.curves)
                or sum(len(c.points) for c in self.curves) > MAX_POINTS):
            raise ValueError("invalid curves")
        for series in self.curves:
            last = position = clock = total = 0
            for layer, line, ms, length in series.points:
                if not max(last, 1) <= layer <= len(self.layers):
                    raise ValueError("invalid layer")
                first, end, duration = self.layers[layer-1]
                if (not max(first, position+1) <= line <= end
                        or not (clock if last == layer else 0) <= ms <= duration
                        or not total <= length <= 10**10):
                    raise ValueError("invalid extrusion order")
                last, position, clock, total = layer, line, ms, length
            if not total:
                raise ValueError("empty extrusion")
        return self


class Builder:
    """One pass with the ordinary statistics parser, bounded independently of file size."""

    def __init__(self):
        self.layers = []
        self.points = defaultdict(list)
        self.buffer = defaultdict(list)
        self.total = defaultdict(float)
        self.debt = defaultdict(float)
        self.step = defaultdict(lambda: 1)
        self.moves = defaultdict(int)
        self.clock = 0
        self.first = 0
        self.timed = True
        self.valid = True
        self.count = 0
        self.detail = 16
        self.density = self.diameter = ()
        self.nozzle_volume = self.filament_map = ()
        self.loaded = {}
        self.residual = {}
        self.flush_correction = 0.0

    def _nozzle(self, tool):
        # G-code's filament_map and nozzle_volume share logical extruder order.
        # The physical left/right numbering in the UI may be reversed.
        if not self.filament_map and len(self.nozzle_volume) == 1:
            return 0
        if tool is not None and 0 <= tool < len(self.filament_map):
            n = self.filament_map[tool]
            if int(n) == n and 1 <= n <= len(self.nozzle_volume):
                return int(n) - 1

    def switch(self, tool):
        if tool is None or not 0 <= tool < 32:
            return
        nozzle = self._nozzle(tool)
        if nozzle is None:
            self.loaded.clear()
            self.residual.clear()
            return
        old = self.loaded.get(nozzle)
        if old is not None and old != tool:
            self.residual[nozzle] = (old, self.nozzle_volume[nozzle])
        self.loaded[nozzle] = tool

    def _residue(self, tool, line, extrusion):
        """Studio charges the volume left in this hotend to its last filament."""
        nozzle = self._nozzle(tool)
        if nozzle not in self.residual or self.loaded.get(nozzle) != tool:
            return extrusion
        old, remaining = self.residual[nozzle]
        def area(i):
            if len(self.diameter) == 1 or i < len(self.diameter):
                return math.pi * (self.diameter[i if len(self.diameter) > 1 else 0] / 2)**2
        old_area, area_now = area(old), area(tool)
        if not old_area or not area_now:
            return extrusion
        volume = min(remaining, extrusion * area_now)
        if volume == remaining:
            del self.residual[nozzle]
        else:
            self.residual[nozzle] = (old, remaining - volume)
        self._deposit(old, line, volume / old_area)
        if max(old, tool) < len(self.density):
            self.flush_correction += volume * (self.density[old] - self.density[tool]) / 1000
        return max(0, extrusion - volume / area_now)

    def start(self, line):
        self.close(line-1)
        self.first = line
        self.timed = True
        self.clock = 0
        self.step.clear()
        self.moves.clear()

    def net(self, tool, virtual, e):
        # A retraction may be repaid in the next feature, on another layer,
        # or after a G92 reset. The breakdown and the cumulative curve must
        # see the same deposited amount. Virtual flushes have their own axis.
        if not e:
            return e
        key = (tool, virtual)
        if e < 0:
            self.debt[key] -= e
            return 0
        paid = min(e, self.debt[key])
        self.debt[key] -= paid
        return e - paid

    def move(self, tool, line, extrusion, spatial, purge, distance, feed):
        if not self.valid or not self.first:
            return
        # F describes nominal motion, not elapsed wall time. A missing feed,
        # unknown path length or unmodelled firmware wait forbids time interpolation.
        if distance is None or not feed or feed <= 0:
            self.timed = False
        else:
            self.clock += 60000 * distance / feed
            if self.clock > 10**9:
                self.timed = False
        if extrusion is None or (extrusion and (tool is None or not 0 <= tool < 32)):
            self.valid = False
            return
        if not extrusion or not (spatial or purge):
            return  # Loading and custom E-only commands are not model deposition.
        if purge and not spatial and self.residual:
            extrusion = self._residue(tool, line, extrusion)
        if extrusion > 1e-10:
            self._deposit(tool, line, extrusion)

    def _deposit(self, tool, line, extrusion):
        self.total[tool] += extrusion
        if self.total[tool] > 10**7:
            self.valid = False
            return
        row = [len(self.layers)+1, line, round(self.clock), round(1000*self.total[tool])]
        self.moves[tool] += 1
        points = self.buffer[tool]
        if points and (self.moves[tool]-2) % self.step[tool]:
            points[-1] = row
        else:
            points.append(row)
        if len(points) > self.detail:
            self.step[tool] *= 2
            points[:] = points[1:-1:2] + [row]

    def close(self, line):
        if not self.valid or not self.first:
            return
        if len(self.layers) >= MAX_LAYERS:
            self.valid = False
            return
        self.layers.append([self.first, max(self.first, line), round(self.clock) if self.timed else 0])
        for tool, points in self.buffer.items():
            if not self.timed:
                for p in points:
                    p[2] = 0
            self.points[tool].extend(points)
            self.count += len(points)
        self.buffer.clear()
        # Drop intermediate checkpoints before sacrificing any layer boundary.
        while self.count > MAX_POINTS and self.detail > 1:
            self.detail //= 2
            for tool, rows in self.points.items():
                self.points[tool] = [row for i, row in enumerate(rows)
                                     if i % 2 or i+1 == len(rows) or rows[i+1][0] != row[0]]
            self.count = sum(len(rows) for rows in self.points.values())
        if self.count > MAX_POINTS:
            self.valid = False

    def result(self, materials):
        if not self.valid or not self.layers:
            return None
        curves = []
        for m in materials:
            ident = m["filament"]
            if not ident or not (rows := self.points.get(ident-1)) or not rows[-1][-1]:
                continue
            mm = self.total[ident-1]
            def parameter(values):
                if len(values) == 1:
                    return values[0]
                return values[ident-1] if len(values) >= ident else None
            d, rho = parameter(self.diameter), parameter(self.density)
            grams = mm * math.pi * (d/2)**2 * rho / 1000 if d and rho else None
            # Slicers round per-material lengths and weights. Normalization is
            # allowed only after an independent agreement check, never to force
            # a discrepant path to fit the declared usage.
            checks = []
            if m["grams"] and grams:
                checks.append(abs(grams-m["grams"]) <= max(.02, .03*m["grams"]))
            if m["meters"]:
                checks.append(abs(mm-1000*m["meters"]) <= max(5, 30*m["meters"]))
            verified = bool(m["grams"] and checks and all(checks))
            curves.append(Series(filament=ident, grams=grams, verified=verified, points=rows))
        if curves:
            return Index(layers=self.layers, curves=curves).model_dump()


def save(db, key, data):
    """Save large, sparse curves separately so an ordinary report never reads all indexes."""
    sha, plate, version = key
    detail = json.loads(data)
    value = detail.pop("extrusion", None) if detail is not None else None
    if value:
        value = Index.model_validate(value).model_dump_json()
        db.execute("INSERT OR REPLACE INTO plate_usage VALUES(?,?,?,?)", (*key, value))
    else:
        db.execute("DELETE FROM plate_usage WHERE sha=? AND plate=?", (sha, plate))
    return json.dumps(detail, separators=(",", ":"))


def window(index, curve, layer):
    """Inclusive bound for one layer in raw integer micrometres."""
    if not (1 <= layer <= len(index.layers)):
        raise ValueError
    points = curve.points
    left = bisect_left(points, [layer])
    right = bisect_left(points, [layer+1])
    return (points[left-1][3] if left else 0, points[right-1][3] if right else 0)


def between(index, curve, layer, cursor, axis):
    """Sparse checkpoints bound the value even for a very long single move."""
    start, stop = window(index, curve, layer)
    first, last, duration = index.layers[layer-1]
    if axis == 1 and not first <= cursor <= last or axis == 2 and not 0 <= cursor <= duration:
        raise ValueError
    points = curve.points
    a = bisect_left(points, [layer])
    b = bisect_left(points, [layer+1])
    i = bisect_right(points, cursor, a, b, key=lambda p: p[axis])
    x, low = (points[i-1][axis], points[i-1][3]) if i > a else (first-1 if axis == 1 else 0, start)
    y, high = (points[i][axis], points[i][3]) if i < b else (last if axis == 1 else duration, stop)
    if cursor == x and axis == 1:
        return low, low, low
    estimate = low + (high-low)*(cursor-x)/(y-x) if y > x else low
    return low, estimate, high
