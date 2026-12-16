"""Resolve real printable geometry in a 3MF, including Bambu split objects."""

import io
import math
import re
import zipfile
import zlib
from collections import defaultdict
from xml.etree import ElementTree as ET
from xml.parsers import expat

import jobs

MAIN = "3D/3dmodel.model"
MODEL = "Metadata/model_settings.config"
LIMIT = 384 * 1024**2
NUMBER = re.compile(r"[1-9][0-9]{0,9}")
ERRORS = (LookupError, ArithmeticError, ValueError, TypeError, RuntimeError, OSError, EOFError,
          zlib.error, expat.ExpatError, ET.ParseError, zipfile.BadZipFile)


def fields(element):
    return {entry.get("key"): entry.get("value") for entry in element.findall("metadata")}


def model_settings(z):
    if MODEL not in z.NameToInfo:
        return ET.Element("config")
    xml = jobs.member(z, MODEL, 4 * 1024**2)
    if b"<!" in xml or b"\x00" in xml:
        raise ValueError
    return ET.fromstring(xml)


def object_id(attrs):
    key = attrs.get("objectid", "")
    if not NUMBER.fullmatch(key):
        raise ValueError
    return key


def reference(name, attrs):
    path = next((v for k, v in attrs.items() if k.rsplit("}", 1)[-1] == "path"), "")
    if path:
        # A production-extension reference names another ZIP member, never a host path.
        if (not path.startswith(("/3D/", "3D/")) or not path.endswith(".model")
                or ".." in path.split("/") or any(c in path for c in "\\:%")):
            raise ValueError
        name = path.removeprefix("/")
    return name, object_id(attrs)


def read_part(z, name):
    """Stream XML without retaining vertex or triangle arrays in Pi memory."""
    parts, builds, stack = {}, defaultdict(list), []
    active = None
    vertices = faces = instances = 0
    parser = expat.ParserCreate(namespace_separator="}")
    vertex_path = ["model", "resources", "object", "mesh", "vertices", "vertex"]
    face_path = ["model", "resources", "object", "mesh", "triangles", "triangle"]

    def refuse(*args):
        raise ValueError

    def start(tag, attrs):
        nonlocal active, vertices, faces, instances
        tag = tag.rsplit("}", 1)[-1]
        if len(stack) > 64:
            raise ValueError
        stack.append(tag)
        if tag == "object" and stack == ["model", "resources", "object"]:
            key = attrs.get("id", "")
            if not NUMBER.fullmatch(key) or key in parts or len(parts) >= 10000:
                raise ValueError
            parts[key] = []
            active = key
        elif tag == "item" and stack == ["model", "build", "item"]:
            instances += 1
            if instances > 10000:
                raise ValueError
            printable = attrs.get("printable", "1")
            if printable not in ("true", "false", "0", "1"):
                raise ValueError
            builds[object_id(attrs)].append((reference(name, attrs), printable in ("true", "1")))
        elif active is not None:
            if tag == "component" and stack == ["model", "resources", "object", "components", "component"]:
                targets = parts[active]
                if not isinstance(targets, list) or len(targets) >= 10000:
                    raise ValueError
                targets.append(reference(name, attrs))
            elif tag == "mesh" and stack == ["model", "resources", "object", "mesh"]:
                if parts[active] != []:
                    raise ValueError
                vertices = faces = 0
            elif tag == "vertex" and stack == vertex_path:
                if faces or not all(math.isfinite(float(attrs[k])) for k in ("x", "y", "z")):
                    raise ValueError
                vertices += 1
            elif tag == "triangle" and stack == face_path:
                # Referenced coordinates matter, not face_count metadata or a PNG.
                a, b, c = int(attrs["v1"]), int(attrs["v2"]), int(attrs["v3"])
                if min(a, b, c) < 0 or max(a, b, c) >= vertices:
                    raise ValueError
                if a != b and b != c and c != a:
                    faces += 1

    def end(tag):
        nonlocal active
        tag = stack.pop()
        if tag == "mesh" and active is not None and stack == ["model", "resources", "object"]:
            parts[active] = bool(faces)
        elif tag == "object" and stack == ["model", "resources"]:
            active = None

    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = parser.ExternalEntityRefHandler = refuse
    parser.StartElementHandler, parser.EndElementHandler = start, end
    with z.open(name) as f:
        while chunk := f.read(128 * 1024):
            parser.Parse(chunk)
        parser.Parse(b"", True)
    return parts, builds


def inspect(z, plates):
    """Map plate -> printable build count. Zero means absent, None means indeterminate."""
    if (len(z.infolist()) > 2048 or sum(i.file_size for i in z.infolist()) > LIMIT
            or len({i.filename.casefold() for i in z.infolist()}) != len(z.infolist())):
        raise ValueError
    if MAIN not in z.NameToInfo:
        return dict.fromkeys(plates, 0)
    root, builds = read_part(z, MAIN)
    documents = {MAIN: root}
    resolved = {}

    def present(ref, parents=()):
        if ref in resolved:
            return resolved[ref]
        if len(parents) >= 32 or ref in parents:
            raise ValueError
        path, key = ref
        if path not in documents:
            if path not in z.NameToInfo:
                return False
            documents[path] = read_part(z, path)[0]
        parts = documents[path].get(key)
        if not isinstance(parts, bool):
            parts = bool(parts) and all(present(p, (*parents, ref)) for p in parts)
        resolved[ref] = parts
        return parts

    plan = model_settings(z)
    assigned = {}
    for i, element in enumerate(plan.findall("plate"), 1):
        info = fields(element)
        number = int(info.get("plater_id", i))
        if number in assigned:
            raise ValueError
        assigned[number] = []
        for obj in element.findall("model_instance"):
            data = fields(obj)
            instance = int(data.get("instance_id", 0))
            if instance < 0:
                raise ValueError
            assigned[number].append((data["object_id"], instance))
    sliced = {int(m[1]) for name in z.namelist()
              if (m := re.fullmatch(r"Metadata/plate_([1-9]\d{0,3})\.gcode", name))}
    result = {}
    for plate in plates:
        if sliced and plate not in sliced:
            result[plate] = None
            continue
        if plate in assigned:
            keys = assigned[plate]
        elif assigned:
            result[plate] = 0
            continue
        elif len(sliced) > 1:
            result[plate] = None if builds else 0
            continue
        else:
            keys = [(key, i) for key in builds for i in range(len(builds[key]))]
        if any(idx >= len(builds.get(key, ())) for key, idx in keys) or len(set(keys)) != len(keys):
            result[plate] = 0
            continue
        selected = [builds[k][i][0] for k, i in keys if builds[k][i][1]]
        result[plate] = len(selected) if all(present(ref) for ref in selected) else 0
    return result


def summary(data, plates):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            counts = inspect(z, plates)
        return {str(k): bool(v) if v is not None else None for k, v in counts.items()}
    except ERRORS:
        return {str(k): None for k in plates}
