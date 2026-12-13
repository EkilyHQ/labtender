"""Read-only 3MF display data. Never use it to authorize or plan a print."""
import io
import json
import re
import zipfile
import zlib
from xml.etree import ElementTree as ET

import jobs
from filament_catalog import MATERIAL_NAMES
from materials import color_fields
from telemetry import MATERIALS, integer, numeric

PLATES = {
    "Textured PEI Plate": "纹理 PEI 打印板",
    "Smooth PEI Plate": "光面 PEI 打印板",
    "High Temp Plate": "高温打印板",
    "Cool Plate": "低温打印板",
    "Engineering Plate": "工程打印板",
    "Cool Plate SuperTack": "低温增粘打印板",
}
BED_SETTINGS = {
    "Textured PEI Plate": "textured_plate_temp",
    "Cool Plate": "cool_plate_temp",
    "High Temp Plate": "hot_plate_temp",
    "Smooth PEI Plate": "hot_plate_temp",
    "Engineering Plate": "eng_plate_temp",
    "Cool Plate SuperTack": "supertack_plate_temp",
}
READ_ERRORS = (LookupError, ArithmeticError, AttributeError, TypeError, ValueError, RuntimeError,
               OSError, EOFError, zlib.error, ET.ParseError, zipfile.BadZipFile)


def text(value, limit=80):
    if isinstance(value, str) and 0 < len(value.strip()) <= limit and value.isprintable():
        return value.strip()


def flag(value):
    if value in ("true", "1", 1):
        return True
    if value in ("false", "0", 0):
        return False


def at(values, index):
    if isinstance(values, list) and 0 <= index < len(values):
        return values[index]


def compact(**fields):
    return {k: v for k, v in fields.items() if v is not None and v != []}


def header(z, plate):
    # Only read the slicer's comment header. Never execute instructions or expose raw G-code.
    path = f"Metadata/plate_{plate}.gcode"
    info = z.getinfo(path)
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return {}
    with z.open(info) as stream:
        head = stream.read(128 * 1024).split(b"CONFIG_BLOCK_END", 1)[0]
    values = {}
    for line in head.decode("utf-8", "replace").splitlines():
        if not line.startswith(";"):
            if line.strip():
                break
            continue
        match = re.fullmatch(r";\s*([a-z_]+|total layer number)\s*[:=]\s*(.{1,1024})", line)
        if match:
            values[match[1]] = match[2].strip()
    return values


def nozzles(project, fields, g):
    diameters = fields.get("nozzle_diameters") or g.get("nozzle_diameter")
    values = diameters.split(",") if diameters else project.get("nozzle_diameter")
    if not isinstance(values, list) or not 1 <= len(values) <= 8:
        return [], []
    count = len(values)
    types = (g["nozzle_type"].split(",") if g.get("nozzle_type") else project.get("nozzle_type"))
    # Multi-tool project presets may repeat a setting per flow variant.
    if not isinstance(types, list) or len(types) != count:
        types = [types[0]] * count if isinstance(types, list) and types and all(
            item == types[0] for item in types) else []
    mapping = (g["physical_extruder_map"].split(",") if g.get("physical_extruder_map")
               else project.get("physical_extruder_map"))
    physical = [integer(at(mapping, i), count - 1) for i in range(count)] if count > 1 else [0]
    if set(physical) != set(range(count)):
        physical = [None] * count
    tools = []
    for i, value in enumerate(values):
        kind = text(at(types, i), 40)
        tools.append(compact(
            number=physical[i] + 1 if physical[i] is not None else None,
            diameter=numeric(value, 0.1, 2), material=MATERIALS.get(kind, kind),
        ))
    return tools, sorted(tools, key=lambda item: item.get("number", 0))


def filaments(plate, fields, project, g, tools, bed):
    if plate is None:
        return []
    mapping = fields.get("filament_maps", "").split() or g.get("filament_map", "").split(",")
    kinds = project.get("filament_type")
    count = len(kinds) if isinstance(kinds, list) else 0
    rows = []
    for f in plate.findall("filament")[:32]:
        ident = integer(f.get("id"), 32)
        grams = numeric(f.get("used_g"), 0, 100000)
        meters = numeric(f.get("used_m"), 0, 100000)
        if not ident or (grams == 0 and not meters):
            continue
        index = ident - 1
        logical = 1 if len(tools) == 1 else integer(at(mapping, index), len(tools))
        tool = at(tools, logical - 1) if logical else None
        project_type = text(at(kinds, index), 32)
        kind = text(f.get("type"), 32) or project_type
        profile = text(f.get("tray_info_idx"), 40) or text(at(project.get("filament_ids"), index), 40)
        rgba = text(f.get("color"), 9) or text(at(project.get("filament_colour"), index), 9)
        color = None
        if rgba and re.fullmatch(r"#?[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?", rgba):
            rgba = rgba.lstrip("#").upper()
            if rgba[6:] != "00":
                color = rgba[:6]
        names = color_fields(dict(profile=profile, color=color)) if color else {}

        def temperature(key):
            # G-code uses one temperature per filament. Project arrays may include
            # multiple tool variants, so never index a flattened array as a spool list.
            settings = g[key].split(",") if key in g else project.get(key)
            if isinstance(settings, list) and len(settings) == count:
                return numeric(at(settings, index), 1, 500)

        bed_key = BED_SETTINGS.get(bed)
        rows.append(compact(
            id=ident, type=kind, profile=profile, materialName=MATERIAL_NAMES.get(profile, kind),
            projectType=project_type if project_type and kind.upper() != project_type.upper() else None,
            color=color, **names, grams=grams, meters=meters, nozzle=tool.get("number") if tool else None,
            object=flag(f.get("used_for_object")), support=flag(f.get("used_for_support")),
            diameter=numeric(at(project.get("filament_diameter"), index), 0.5, 5),
            nozzleTemperature=temperature("nozzle_temperature"),
            firstNozzleTemperature=temperature("nozzle_temperature_initial_layer"),
            bedTemperature=temperature(bed_key) if bed_key else None,
            firstBedTemperature=temperature(bed_key + "_initial_layer") if bed_key else None,
        ))
    return rows


def describe(z, index, project, plates):
    matches = []
    for plate in plates:
        fields = {m.get("key"): m.get("value", "") for m in plate.findall("metadata")}
        if fields.get("index", str(index) if len(plates) == 1 else "") == str(index):
            matches.append((plate, fields))
    plate, fields = matches[0] if len(matches) == 1 else (None, {})
    try:
        g = header(z, index)
    except READ_ERRORS:
        g = {}

    def setting(key):
        return g.get(key, project.get(key))

    bed = text(setting("curr_bed_type"))
    tools, ordered = nozzles(project, fields, g)
    rows = filaments(plate, fields, project, g, tools, bed)
    density = text(setting("sparse_infill_density"), 16)
    return compact(
        model=text(setting("printer_model")), bed=PLATES.get(bed, bed),
        nozzles=ordered, filaments=rows, grams=numeric(fields.get("weight"), 0, 100000),
        seconds=integer(fields.get("prediction"), 31536000),
        layerHeight=numeric(setting("layer_height"), 0.001, 5),
        firstLayerHeight=numeric(setting("initial_layer_print_height"), 0.001, 5),
        layers=integer(g.get("total layer number"), 1000000),
        height=numeric(g.get("max_z_height"), 0.01, 10000),
        walls=integer(setting("wall_loops")), topLayers=integer(setting("top_shell_layers")),
        bottomLayers=integer(setting("bottom_shell_layers")),
        density=numeric(density.removesuffix("%"), 0, 100) if density else None,
        infill=text(setting("sparse_infill_pattern"), 48),
        support=flag(fields.get("support_used", setting("enable_support"))),
        primeTower=flag(setting("enable_prime_tower")), brim=text(setting("brim_type"), 40),
        printProfile=text(setting("print_settings_id"), 100),
    )


def describe_plates(z, indexes, project, root):
    plates = root.findall(".//plate")
    result = {}
    for index in indexes:
        try:
            result[index] = describe(z, index, project, plates)
        except READ_ERRORS:
            # An optional display field must never block the original file or other plates.
            result[index] = {}
    return result


def read_slices(data, indexes):
    """Read an allowlist from existing archives, including older files missing project data."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if len(z.infolist()) > 2048 or len(set(z.namelist())) != len(z.infolist()):
                return {}
            try:
                project = json.loads(jobs.member(z, "Metadata/project_settings.config", 2 * 1024**2))
            except READ_ERRORS:
                project = {}
            try:
                raw = jobs.member(z, "Metadata/slice_info.config", 524288).decode("utf-8-sig")
                if "<!" in raw or "\0" in raw:
                    raise ValueError
                root = ET.fromstring(raw)
            except READ_ERRORS:
                root = ET.Element("config")
            return describe_plates(z, indexes, project if isinstance(project, dict) else {}, root)
    except READ_ERRORS:
        return {}
