"""Bundled slicing provider. Resolve only operator-installed binaries and profiles."""

import io
import json
import math
import os
import re
import shutil
import stat
import struct
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import compute_policy
import jobs
import model_mesh
import reprint

DIAMETERS = ("0.2", "0.4", "0.6", "0.8")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,36}")
BEDS = {"textured": "Textured PEI Plate", "smooth": "High Temp Plate"}
OUTPUT = "output.gcode.3mf"


class Invalid(Exception):
    """A safe, user-facing local error. Never display CLI logs from a peer."""


def installation():
    override = os.environ.get("LABTENDER_BAMBU_STUDIO")
    if override:
        candidates = [Path(override)]
    elif os.name == "nt":
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Bambu Studio"
        candidates = [base / "bambu-studio.exe", base / "BambuStudio.exe"]
    elif sys.platform == "darwin":
        bundles = sorted(
            (Path.home() / "Applications/Bambu Studio").glob("BambuStudio-*.app"), reverse=True
        )
        bundles += [Path("/Applications/BambuStudio.app"), Path("/Applications/Bambu Studio.app")]
        candidates = [p / "Contents/MacOS/BambuStudio" for p in bundles]
    else:
        candidates = [
            Path("/usr/bin/bambu-studio"),
            Path("/opt/BambuStudio/bin/bambu-studio"),
            Path("/usr/local/bin/bambu-studio"),
        ]
    for exe in candidates:
        if not exe.is_absolute() or not exe.is_file() or not os.access(exe, os.X_OK):
            continue
        exe = exe.resolve()
        base = exe.parent
        resources = [
            base / "resources",
            base.parent / "Resources",
            base.parent / "share/BambuStudio",
            base.parent / "share/bambu-studio",
            base.parent / "resources",
        ]
        for directory in resources:
            profiles = directory / "profiles/BBL"
            if (profiles / "machine").is_dir():
                return exe, profiles
    return None, None


def preset(root, category, name, parents=()):
    if (
        not isinstance(name, str)
        or len(parents) >= 16
        or name in parents
        or any(c in name for c in "/\\:;")
        or name in ("", ".", "..")
    ):
        raise ValueError
    settings = json.loads((root / category / (name + ".json")).read_bytes())
    if settings.get("name") != name:
        raise ValueError
    branch = (*parents, name)
    base = settings.pop("inherits", None)
    result = preset(root, category, base, branch) if base else {}
    for fragment in settings.pop("include", []):
        result.update(preset(root, category, fragment, branch))
    return result | settings


def stock(root, model, nozzle):
    machine = preset(root, "machine", f"Bambu Lab {model} {nozzle} nozzle")
    process = preset(root, "process", machine["default_print_profile"])
    material = preset(root, "filament", machine["default_filament_profile"][0])
    if (
        machine.get("printer_model") != "Bambu Lab " + model
        or not machine.get("nozzle_diameter")
        or set(machine["nozzle_diameter"]) != {nozzle}
        or not machine.get("machine_start_gcode")
        or not machine.get("machine_end_gcode")
        or material.get("filament_type") != ["PLA"]
        or material.get("filament_id") != "GFA00"
    ):
        raise ValueError
    return machine, process, material


def check_stl(raw):
    binary = len(raw) > 84 and 84 + struct.unpack_from("<I", raw, 80)[0] * 50 == len(raw)
    if binary:
        # Some exporters leave the facet normals blank. Studio can reject the
        # entire file in that case. Rebuild only missing normals from winding
        # on the temporary copy, preserving every coordinate and attribute.
        copy = None
        for index, facet in enumerate(struct.iter_unpack("<12fH", memoryview(raw)[84:])):
            if not all(map(math.isfinite, facet[:12])):
                raise Invalid("STL 包含无效坐标，请在建模软件中重新导出。")
            if any(facet[:3]):
                continue
            ax, ay, az, bx, by, bz, cx, cy, cz = facet[3:12]
            ux, uy, uz = bx - ax, by - ay, bz - az
            vx, vy, vz = cx - ax, cy - ay, cz - az
            x, y, z = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            length = math.hypot(x, y, z)
            if not length:
                continue
            if copy is None:
                copy = bytearray(raw)
            struct.pack_into("<3f", copy, 84 + index * 50, x / length, y / length, z / length)
        return copy if copy is not None else raw
    if not (
        re.match(rb"\s*solid(?:\s|$)", raw, flags=re.IGNORECASE)
        and b"endsolid" in raw[-2048:].lower()
        and b"\x00" not in raw
    ):
        raise Invalid("无法读取 STL，请检查模型格式。")
    return raw


def project_options(pairs):
    # Parse all objects (including nested fields and escaped JSON keys)
    # without letting two parsers disagree over duplicate settings.
    values = {}
    for key, value in pairs:
        if key in values:
            raise Invalid("工程中有重复的配置项，请重新保存工程。")
        if key.casefold().startswith("post_process") and value not in ([], "", None):
            raise Invalid("请移除工程中的后处理脚本。")
        values[key] = value
    return values


def check_project(raw, model, *, archived=False):
    """Require a Bambu project with printable geometry. Never extract archive members."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if (
            len(members) > 2048
            or sum(m.file_size for m in members) > 384 * 1024**2
            or len({m.filename.casefold() for m in members}) != len(members)
            or "3D/3dmodel.model" not in archive.namelist()
        ):
            raise Invalid("请使用包含模型的 Bambu Studio 3MF 工程。")
        for item in members:
            name = item.filename
            if (
                item.orig_filename != name
                or len(name) > 512
                or not name.isprintable()
                or "\\" in name
                or ":" in name
                or "%" in name
                or item.flag_bits & 1
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or stat.S_ISLNK(item.external_attr >> 16)
                or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))
            ):
                raise Invalid("3MF 工程包含不支持的文件。")
            if name.lower().endswith((".gcode", ".gco", ".gcode.md5")):
                if archived and re.fullmatch(r"Metadata/plate_[1-9][0-9]{0,3}\.gcode(?:\.md5)?", name):
                    continue
                raise Invalid("此文件已切片，请在「新建任务」中直接上传。")
            if name.lower().endswith((".rels", ".config", ".xml", ".json", ".model", ".svg")):
                if name.lower().endswith(".rels"):
                    xml = jobs.member(archive, name, 512 * 1024)
                    if b"<!" in xml or b"\0" in xml:
                        raise ValueError
                    for entry in ET.fromstring(xml):
                        target = entry.get("Target", "")
                        if (
                            entry.get("TargetMode", "Internal") != "Internal"
                            or ":" in target
                            or "\\" in target
                            or "%" in target
                            or target.startswith("//")
                            or ".." in target.split("/")
                        ):
                            raise Invalid("不支持含外部链接的工程。")
                with archive.open(item) as stream:
                    tail = b""
                    while chunk := stream.read(128 * 1024):
                        block = (tail + chunk).lower()
                        if (
                            b"<!doctype" in block
                            or b"<!entity" in block
                            or b"\0" in block
                            or b"file://" in block
                            or re.search(rb'(?:path|href)\s*=\s*["\x27](?:[a-z]+:|//|\.\.|\\\\)', block)
                            or (b"post_process" in block and name != "Metadata/project_settings.config")
                        ):
                            raise Invalid("不支持外部资源或后处理脚本。")
                        tail = block[-128:]
        config = json.loads(
            jobs.member(archive, "Metadata/project_settings.config", 2 * 1024**2),
            object_pairs_hook=project_options,
        )
        if (
            not isinstance(config, dict)
            or not isinstance(config.get("printer_model"), str)
            or (not archived and config["printer_model"].removeprefix("Bambu Lab ") != model)
        ):
            raise Invalid("工程机型与目标打印机不符，请先在 Bambu Studio 中切换机型。")
        return config



# These are structural model properties. Machine commands, per-object print settings,
# old toolpaths, layer scripts and slicer overrides never enter a new preset.
OBJECT_FIELDS = {
    "name", "matrix", "extruder", "source_object_id", "source_volume_id",
    "source_offset_x", "source_offset_y", "source_offset_z", "object_id", "instance_id",
    "identify_id", "plater_id", "plater_name", "locked", "face_count",
}


def filament_for(root, machine, standard, ident, profile):
    if ident == standard["filament_id"]:
        return standard
    # Only resolve files under the installed, trusted preset tree. Project names
    # are hints, not arbitrary preset paths or a substitute for a material ID.
    label = profile.split(" @")[0]
    for file in sorted((root / "filament").glob("*.json")):
        if file.stem.split(" @")[0] != label:
            continue
        value = preset(root, "filament", file.stem)
        if (value.get("filament_id") == ident and value.get("instantiation") != "false"
                and machine["name"] in value.get("compatible_printers", [])):
            return value
    raise Invalid("目标喷嘴没有此耗材的官方预设。可更换喷嘴，或在 Bambu Studio 中指定兼容耗材。")


def rebuild_settings(root, options, original, mapping):
    machine, process, basic = stock(root, options["model"], options["diameter"])
    colors = original.get("filament_colour")
    if (not isinstance(colors, list) or not 1 <= len(colors) <= 32
            or any(not isinstance(c, str) or not re.fullmatch(r"#[\dA-Fa-f]{6}(?:[\dA-Fa-f]{2})?", c)
                   for c in colors)):
        raise Invalid("工程缺少可核对的耗材颜色，请在 Bambu Studio 中重新指定。")
    colors = [c[:7].upper() for c in colors]
    count = len(colors)
    if options["material"] == "basic":
        filaments = [basic] * count
    else:
        ids, names = original.get("filament_ids"), original.get("filament_settings_id")
        if not (isinstance(ids, list) and len(ids) == count and all(isinstance(i, str) and i for i in ids)):
            raise Invalid("工程耗材编号不完整，请明确选择目标耗材。")
        names = names if isinstance(names, list) and len(names) == count else [""] * count
        filaments = [filament_for(root, machine, basic, i, name) for i, name in zip(ids, names)]
    # Bambu encodes a vector per material, sometimes per extruder variant as well.
    settings = machine | process
    for key, default in basic.items():
        if isinstance(default, list):
            settings[key] = [n for f in filaments for n in f.get(key, default)]
    for field in ("type", "name", "setting_id", "instantiation", "from", "compatible_printers",
                  "filament_id", "compatible_printers_condition"):
        settings.pop(field, None)
    if len(machine["nozzle_diameter"]) == 1:
        mapping = ["1"] * count
    elif not isinstance(mapping, list) or len(mapping) != count or not all(n in ("1", "2") for n in mapping):
        # Do not silently collapse an original dual-tool plate onto one feeder.
        if len(original.get("nozzle_diameter", [])) > 1:
            raise Invalid("原盘双喷嘴分配不完整，请在 Bambu Studio 中核对耗材和喷嘴。")
        mapping = ["1"] * count
    settings.update(
        curr_bed_type=BEDS[options["bed"]], printer_settings_id=machine["name"],
        print_settings_id=process["name"], default_filament_colour=colors, filament_colour=colors,
        filament_map=mapping, filament_volume_map=["0"] * count, filament_map_mode="Manual",
        filament_settings_id=[f["name"] for f in filaments], filament_ids=[f["filament_id"] for f in filaments],
    )
    # Preserve sequential layouts and tower choices: enabling a new tower in a
    # fully populated plate can overlap a model. Studio still checks collisions.
    if original.get("print_sequence") in ("by object", "by layer"):
        settings["print_sequence"] = original["print_sequence"]
    for key in ("enable_prime_tower", "enable_support"):
        if original.get(key) in ("0", "1"):
            settings[key] = original[key]
    for key in ("support_filament", "support_interface_filament"):
        value = original.get(key, "0")
        if not isinstance(value, str) or not value.isdigit() or int(value) > count:
            raise Invalid("支撑耗材的分配不完整，请在 Bambu Studio 中核对。")
        settings[key] = value
    return settings


def model_config(tree, settings):
    for parent in tree.iter():
        for element in list(parent):
            if element.tag == "metadata" and element.get("key", "face_count") not in OBJECT_FIELDS:
                parent.remove(element)
            elif element.tag not in {"metadata", "object", "part", "mesh_stat", "plate",
                                    "model_instance", "assemble", "assemble_item"}:
                parent.remove(element)
    for plate in tree.findall("plate"):
        for key, value in (
            ("filament_map_mode", "Manual"), ("filament_maps", " ".join(settings["filament_map"])),
            ("filament_volume_maps", " ".join(settings["filament_volume_map"])),
        ):
            ET.SubElement(plate, "metadata", key=key, value=value)
    return ET.tostring(tree, encoding="utf-8", xml_declaration=True)


def archived_materials(z, plate):
    raw = jobs.member(z, "Metadata/slice_info.config", 524288)
    if b"<!" in raw or b"\x00" in raw:
        raise Invalid("无法验证原盘的耗材分配。")
    selected = [el for el in ET.fromstring(raw).findall(".//plate")
                if model_mesh.fields(el).get("index") == str(plate)]
    if len(selected) != 1:
        raise Invalid("无法定位原盘的切片信息。")
    # Older archives can lack pause_list. Check the selected stream as well
    # without ever replaying or inserting the old commands in the new file.
    if (selected[0].find("pause_list/pause") is not None
            or "Metadata/custom_gcode_per_layer.xml" in z.NameToInfo
            or contains_pause(z, plate)):
        raise Invalid("原盘含暂停或自定义分层指令。更换层高可能改变嵌件位置，请在 Bambu Studio 中核对后重新切片。")
    used = {int(f.get("id")) - 1 for f in selected[0].findall("filament")
            if f.get("used_for_object") == "true"}
    # The sliced plate may override the project's default extruder map.
    return used, model_mesh.fields(selected[0]).get("filament_maps", "").split()


def contains_pause(z, plate):
    stop = re.compile(rb"(?im)^[ \t]*(?:M400[ \t]+U1|M0?0|M0?1|M600)\b")
    tail = b""
    with z.open(f"Metadata/plate_{plate}.gcode") as stream:
        while chunk := stream.read(256 * 1024):
            block = tail + chunk
            if stop.search(block):
                return True
            tail = block[-96:]
    return False


def rebuild_project(raw, root, options, path):
    """Build a new project; never slice an archived G-code stream or run project scripts."""
    original = check_project(raw, None, archived=True)
    plate = int(options["plate"])
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        count = model_mesh.inspect(z, [plate])[plate]
        if not count or f"Metadata/plate_{plate}.gcode" not in z.NameToInfo:
            raise Invalid("这盘没有完整的可打印网格，请使用保留模型的 3MF 工程。")
        original_materials, sliced_map = archived_materials(z, plate)
        tree = model_mesh.model_settings(z)
        mapping = original.get("filament_map")
        for i, item in enumerate(tree.findall("plate"), 1):
            fields = model_mesh.fields(item)
            if int(fields.get("plater_id", i)) == plate and fields.get("filament_maps"):
                mapping = fields["filament_maps"].split()
        settings = rebuild_settings(root, options, original, sliced_map or mapping)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
            for name in z.namelist():
                if (name in ("[Content_Types].xml", "_rels/.rels")
                        or name.startswith("3D/") and name.endswith((".model", ".rels"))
                        or re.fullmatch(r"Metadata/(?:plate(?:_no_light)?|top|pick)_\d+(?:_small)?\.png", name)):
                    with z.open(name) as src, out.open(name, "w") as dest:
                        shutil.copyfileobj(src, dest, 128 * 1024)
            out.writestr(model_mesh.MODEL, model_config(tree, settings))
            out.writestr("Metadata/project_settings.config", json.dumps(settings))
    settings["_instances"] = count
    settings["_materials"] = original_materials
    return settings


def verify_rebuild(obj, plan, plate, expected):
    with zipfile.ZipFile(obj.buf) as z:
        if model_mesh.inspect(z, [plate])[plate] != expected["_instances"]:
            raise Invalid("切片后的模型数量与原盘不一致，请在 Bambu Studio 中核对排布。")
    if not expected["_materials"].issubset({f["index"] for f in plan["filaments"]}):
        raise Invalid("切片后有模型耗材缺失，请核对细节尺寸、喷嘴和颜色分配。")
    physical = [int(n) for n in expected["physical_extruder_map"]]
    for filament in plan["filaments"]:
        index = filament["index"]
        if (not 0 <= index < len(expected["filament_ids"]) or filament["profile"] != expected["filament_ids"][index]
                or filament["color"] != expected["filament_colour"][index][1:]):
            raise Invalid("切片的耗材编号或颜色与选择不一致，已停止交付。")
        if filament["tool"] != physical[int(expected["filament_map"][index]) - 1]:
            raise Invalid("切片后的耗材与喷嘴分配发生变化，请在 Bambu Studio 中核对。")


class BambuStudio:
    policy = compute_policy.SLICE
    reslice = True
    id = "bambu-studio"
    name = "Bambu Studio"
    version = "1.1.0"
    capability = "slice"

    def __init__(self):
        self.presets = []
        self.exe, self.profiles = None, None
        try:
            self.exe, self.profiles = installation()
        except (OSError, RuntimeError, ValueError):
            return
        if not self.exe:
            return
        for path in sorted((self.profiles / "machine").glob("Bambu Lab * nozzle.json")):
            match = re.fullmatch(r"Bambu Lab (.+) (0\.[2468]) nozzle", path.stem)
            if not match or not MODEL.fullmatch(match[1]):
                continue
            model, diameter = match.groups()
            try:
                _, process, _ = stock(self.profiles, model, diameter)
                self.presets.append(
                    dict(model=model, diameter=diameter, quality=process["name"].split(" @")[0])
                )
            except (KeyError, IndexError, AttributeError, RecursionError, ValueError, TypeError, OSError):
                continue

    def prepare(self, folder, raw, options):
        if not self.exe or not self.profiles:
            raise Invalid("切片主机未找到 Bambu Studio 和官方预设。")
        model, kind = options["model"], options["format"]
        argv = [
            str(self.exe),
            "--datadir",
            str(folder / "user"),
            "--debug",
            "2",
            "--outputdir",
            str(folder),
            "--mstpp",
            "540",
            "--mtcpp",
            "1500000",
        ]
        (folder / "user").mkdir()
        if kind == "mesh":
            if not any(p["model"] == model and p["diameter"] == options["diameter"] for p in self.presets):
                raise Invalid("主机没有适用的官方喷嘴预设。")
            source = folder / "project.3mf"
            expected = rebuild_project(raw, self.profiles, options, source)
            argv += ["--arrange", "0", "--orient", "0"]
            return argv + ["--slice", options["plate"], "--export-3mf", OUTPUT, str(source)], expected
        if kind == "stl":
            raw = check_stl(raw)
            nozzle, bed, color = options["diameter"], options["bed"], options["color"]
            if not any(p["model"] == model and p["diameter"] == nozzle for p in self.presets):
                raise Invalid("主机没有适用的官方喷嘴预设。")
            machine, process, filament = stock(self.profiles, model, nozzle)
            process["curr_bed_type"] = BEDS[bed]
            filament["filament_colour"] = ["#" + color]
            for key, data in [("machine", machine), ("process", process), ("filament", filament)]:
                (folder / (key + ".json")).write_text(
                    json.dumps(data, ensure_ascii=False), encoding="utf-8"
                )
            argv += [
                "--load-settings",
                "machine.json;process.json",
                "--load-filaments",
                "filament.json",
                "--arrange",
                "1",
                "--ensure-on-bed",
            ]
            expected = machine | {"curr_bed_type": BEDS[bed]}
        else:
            expected = check_project(raw, model)
            argv += ["--arrange", "0"]
        source = folder / ("input." + kind)
        source.write_bytes(raw)
        return argv + ["--slice", options["plate"], "--export-3mf", OUTPUT, str(source)], expected

    def verify(self, folder, options, expected):
        result = folder / OUTPUT
        if not result.is_file() or result.is_symlink() or result.stat().st_size > jobs.LIMIT:
            raise Invalid("未生成切片或结果超过 24 MiB，请简化模型后重试。")
        report = json.loads((folder / "result.json").read_bytes())
        if report.get("return_code") != 0 or not report.get("sliced_plates"):
            raise Invalid("切片主机没有完成所选打印盘，请检查工程。")
        warnings = any(p.get("warning_message") for p in report["sliced_plates"])
        plate = int(options["plate"])
        with io.BytesIO(result.read_bytes()) as f:
            obj = jobs.Archive(f, OUTPUT, plate)
            plan = reprint.slice_plan(obj, uploaded=True)
            if (
                plan["model"] != expected["printer_model"]
                or sorted(plan["nozzles"].values()) != sorted(map(float, expected["nozzle_diameter"]))
                or plan["bed"] != reprint.PLATES.get(expected["curr_bed_type"], expected["curr_bed_type"])
            ):
                raise Invalid("切片的机型、喷嘴或板型与输入不符，已停止交付。")
            if options["format"] == "mesh":
                verify_rebuild(obj, plan, plate, expected)
            if options["format"] == "stl":
                (filament,) = plan["filaments"]
                if filament["color"] != options["color"] or filament["profile"] != "GFA00":
                    raise Invalid("切片耗材与所选预设不符。")
            return dict(
                sha256=obj.info["sha256"],
                size=obj.info["size"],
                plate=plate,
                warning=warnings,
                preview=options["format"] == "mesh" and obj.info["paths"],
                seconds=obj.info.get("seconds"),
                grams=obj.info.get("grams"),
            )
