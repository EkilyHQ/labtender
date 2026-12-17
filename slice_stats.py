"""Estimate tagged material changes and prime towers in an archived Bambu plate.

Only tagged path motion is measurable here. Firmware waits, material loading,
and purging into a model/support are deliberately not classified as waste.
"""

import hashlib
import io
import math
import re
import zipfile

import extrusion_index
from jobs import LIMIT
from slice_info import read_slices

VERSION = 3
_MAX_PATH = 128 * 1024**2
_TOOL = re.compile(rb"(?:T|M621\s+S)([0-9]{1,2})A?(?=\s|;|$)")
_FIELD = re.compile(rb"\b([XYIJEF])([-+]?(?:\d+(?:\.\d*)?|\.\d+))(?=\s|$)")


def _vector(line, limit=30):
    try:
        values = [float(v) for v in re.split(rb"[,;]", re.split(rb"[:=]", line, maxsplit=1)[1])]
        if 1 <= len(values) <= 64 and all(0 < v <= limit for v in values):
            return values
    except (ValueError, IndexError):
        pass
    return []


def _length(command, start, end, fields):
    if None in start or None in end:
        return None
    dx, dy = end[0] - start[0], end[1] - start[1]
    if command in (b"G0", b"G1"):
        return math.hypot(dx, dy)
    # XY circular interpolation with relative I/J centre offsets.
    i, j = fields.get(b"I", 0), fields.get(b"J", 0)
    radius = math.hypot(i, j)
    if not radius or abs(math.hypot(dx - i, dy - j) - radius) > max(0.05, radius / 100):
        return None
    angle = math.atan2(dy - j, dx - i) - math.atan2(-j, -i)
    sweep = (angle if command == b"G3" else -angle) % math.tau
    return radius * (sweep or math.tau)


class _Motion:
    def __init__(self):
        self.relative = False
        self.relative_e = True
        self.xy = (None, None)
        self.e = self.feed = None

    def move(self, line, reset=False):
        fields = {k: float(v) for k, v in _FIELD.findall(line)}
        if any(abs(v) > 10**7 for v in fields.values()):
            raise ValueError
        if not reset and b"F" in fields:
            self.feed = fields[b"F"]
        start = self.xy
        self.xy = tuple(
            x if k not in fields else fields[k] if reset or not self.relative
            else None if x is None else x + fields[k]
            for k, x in zip((b"X", b"Y"), start)
        )
        delta = fields.get(b"E", 0)
        if b"E" in fields:
            if reset or not self.relative_e:
                previous, self.e = self.e, delta
                delta = None if previous is None else delta - previous
            elif self.e is not None:
                self.e += delta
        return fields, start, delta


class _Usage:
    def __init__(self):
        self.grams = 0.0
        self.seconds = 0.0

    def add(self, length, density, distance, speed):
        if self.grams is not None:
            self.grams = None if density is None else self.grams + length * density
        if self.seconds is not None:
            self.seconds = (self.seconds + 60 * distance / speed
                            if distance is not None and distance > 0 and speed else None)

    def result(self, known):
        return {k: v if known else None for k, v in vars(self).items()}


def estimate(stream, progress=None, indexer=None):
    """Stream one plate. Never evaluate macros or count commands in the config block."""
    density, diameter = [], []
    tool = None
    changes = 0
    marker = None
    flush, tower = _Usage(), _Usage()
    model, support = _Usage(), _Usage()
    feature = None
    virtual = _Motion()
    motion = _Motion()
    layers = features = bambu = tagged = tower_tag = False
    tower_feature = in_tower = False
    flush_motion = tower_motion = False
    if indexer is None:
        indexer = extrusion_index.Builder()
    lines = 0
    while raw := stream.readline(65537):
        lines += 1
        if progress and lines % 4096 == 0:
            progress(stream.tell())
        if len(raw) > 65536:
            raise ValueError("Oversized G-code line")
        line = raw.strip()
        if not line:
            continue
        virtual_line = False
        if line.startswith(b";"):
            comment = line[1:].strip()
            if comment == b"CHANGE_LAYER":
                indexer.start(lines)
            if not layers:
                if comment.startswith(b"BambuStudio "):
                    bambu = True
                elif comment.startswith(b"VT") and (m := _TOOL.match(comment[1:])):
                    # Studio may omit the physical initial T command.
                    tool = int(m[1])
                elif comment.startswith((b"filament_density:", b"filament_density =")):
                    density = _vector(comment) or density
                elif comment.startswith((b"filament_diameter:", b"filament_diameter =")):
                    diameter = _vector(comment) or diameter
                elif comment.startswith((b"nozzle_volume =", b"nozzle_volume:")):
                    indexer.nozzle_volume = _vector(comment, 5000)
                elif comment.startswith((b"filament_map =", b"filament_map:")):
                    indexer.filament_map = _vector(comment, 32)
                if comment == b"CHANGE_LAYER":
                    indexer.density, indexer.diameter = density, diameter
                    indexer.switch(tool)
                    layers = True
                continue
            if comment == b"MACHINE_END_GCODE_START":
                break
            if comment.startswith((b"FEATURE:", b"TYPE:")):
                section = comment.split(b":", 1)[1].strip().lower()
                features |= section != b"custom"
                tower_feature = section in (b"prime tower", b"wipe tower")
                tower_tag |= tower_feature
                feature = (support if section.startswith(b"support") else
                           model if section in (b"outer wall", b"inner wall", b"sparse infill",
                               b"internal solid infill", b"top surface", b"bottom surface",
                               b"bridge", b"internal bridge", b"overhang wall", b"gap infill",
                               b"ironing", b"solid infill") else None)
                continue
            if comment == b"CHANGE_LAYER":
                tower_feature = False
                feature = None
            if comment == b"WIPE_TOWER_START":
                if in_tower:
                    raise ValueError
                in_tower = tower_tag = True
            elif comment == b"WIPE_TOWER_END":
                if not in_tower:
                    raise ValueError
                in_tower = tower_feature = False
            elif comment in (b"FLUSH_START", b"VFLUSH_START"):
                if marker:
                    raise ValueError
                marker, tagged, flush_motion = comment, True, False
            elif comment in (b"FLUSH_END", b"VFLUSH_END"):
                if not marker or marker.replace(b"START", b"END") != comment or not flush_motion:
                    raise ValueError
                marker = None
            # Virtual flushes on dual-nozzle machines are slicer annotations.
            if comment.startswith(b"VG1 ") and marker == b"VFLUSH_START":
                line = comment[1:]
                virtual_line = True
            else:
                continue
        line = line.partition(b";")[0].strip()
        if line.startswith((b"T", b"M621 ")):
            match = _TOOL.match(line)
            if match and (index := int(match[1])) < 64:
                if layers and tool is not None and tool != index:
                    changes += 1
                if layers:
                    indexer.switch(index)
                tool = index
            continue
        if line in (b"M82", b"M83"):
            motion.relative_e = line == b"M83"
            continue
        if layers and line.startswith((b"M", b"G4")) and line.split(None, 1)[0] in (
                b"M400", b"M109", b"G4", b"M190"):
            indexer.timed = False
        if line not in (b"G90", b"G91") and not line.startswith((b"G0 ", b"G1 ", b"G2 ", b"G3 ", b"G92 ")):
            continue
        if line in (b"G90", b"G91"):
            motion.relative = line == b"G91"
            continue
        if line.startswith(b"G92 "):
            motion.move(line, reset=True)
            continue
        current = virtual if virtual_line else motion
        fields, start, e = current.move(line)
        if layers and (marker != b"VFLUSH_START" or virtual_line):
            spatial = any(k in fields for k in (b"X", b"Y", b"I", b"J"))
            distance = _length(line.split(None, 1)[0], start, current.xy, fields) if spatial else abs(e or 0)
            active = tool if tool is not None else 0 if len(density) == len(diameter) == 1 else None
            e = indexer.net(active, virtual_line, e)
            indexer.move(active, lines, e, spatial, bool(marker), distance, current.feed)
        if (not layers or b"E" not in fields
                or (marker == b"VFLUSH_START" and not virtual_line)):
            continue
        spatial = b"X" in fields or b"Y" in fields or b"I" in fields or b"J" in fields
        if marker:
            # Flush blocks can be nested inside a tower change. Count only
            # standalone purge strokes, never infill or travel / re-prime moves.
            if spatial:
                continue
            flush_motion = True
            if e is None:
                raise ValueError
            usage, distance = flush, e
        elif spatial and (in_tower or tower_feature):
            if e is None:
                raise ValueError
            if e <= 0:
                continue
            tower_motion = True
            usage = tower
            distance = _length(line.split(None, 1)[0], start, motion.xy, fields)
        elif spatial and feature and e is not None and e > 0:
            usage, distance = feature, None
        else:
            continue
        if not e:
            continue
        index = 0 if len(density) == len(diameter) == 1 else tool
        factor = None
        if index is not None and index < min(len(density), len(diameter)):
            factor = math.pi * (diameter[index] / 2)**2 * density[index] / 1000
        usage.add(e, factor, distance, current.feed)
    if not layers or marker or in_tower:
        raise ValueError
    indexer.close(lines)
    if flush.grams is not None:
        flush.grams += indexer.flush_correction
    indexer.valid &= bambu and features
    known = bambu and features and (tool is not None or len(density) == len(diameter) == 1)
    return dict(model=model.grams if model.grams and known else None,
                support=support.grams if model.grams and known else None,
                flush=flush.result(tagged or (known and not changes)),
                tower=tower.result(tower_motion or (known and not tower_tag)),
                changes=changes if known and tool is not None else None)


def analyze(content, sha, plate, report=None):
    if len(content) > LIMIT or hashlib.sha256(content).hexdigest() != sha:
        raise ValueError
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        path = f"Metadata/plate_{plate}.gcode"
        if z.getinfo(path).file_size > _MAX_PATH or z.namelist().count(path) != 1:
            raise ValueError
        with z.open(path) as stream:
            total = max(1, z.getinfo(path).file_size)
            def progress(count):
                report("analyzing", min(88, 10 + int(78 * count / total)))
            indexer = extrusion_index.Builder()
            result = estimate(stream, progress if report else None, indexer)
    if report:
        report("verifying", 92)
    # Only keep the selected plate's used colours, not the configured spool list.
    plate_info = read_slices(content, [plate]).get(plate, {})
    result["materials"] = [
        dict(filament=f.get("id"), nozzle=f.get("nozzle"), rgb=f.get("color"),
             kind=(f.get("type") or "未知").strip().upper(), grams=f.get("grams"), meters=f.get("meters"))
        for f in plate_info.get("filaments", [])
    ]
    result["colors"] = [
        dict(rgb=f["color"], name=f.get("colorName"), grams=f["grams"])
        for f in plate_info.get("filaments", []) if f.get("color") and f.get("grams", 0) > 0
    ]
    try:
        result["extrusion"] = indexer.result(result["materials"])
    except (ValueError, OverflowError):
        # A malformed optional curve cannot invalidate ordinary plate totals.
        result["extrusion"] = None
    return result
