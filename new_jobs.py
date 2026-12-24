"""Short-lived uploads. Unconfirmed documents stay in this collector's memory."""
import asyncio
import hashlib
import io
import json
import re
import secrets
import stat
import time
import zipfile
import zlib
from dataclasses import dataclass
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from fastapi import HTTPException

import jobs
from slice_info import describe_plates
from device_templates import runtime, supports

BAD_UPLOAD = "无法核对切片，请从切片软件导出已切片的 3MF 文件"
STALE = "文件已过期或设备已变化，请重新选择文件"
LIMIT = 64 * 1024**2
TTL = 600


async def read_upload(req, limit):
    size = req.headers.get("content-length")
    if size is not None and (not size.isdecimal() or len(size) > 10 or int(size) > limit):
        raise HTTPException(413, f"文件不能超过 {limit // 1024**2} MiB")
    buf = bytearray()
    try:
        async with asyncio.timeout(60):
            async for chunk in req.stream():
                if len(buf) + len(chunk) > limit:
                    raise HTTPException(413, f"文件不能超过 {limit // 1024**2} MiB")
                buf.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "上传超时，请重新选择文件") from None
    if not buf:
        raise HTTPException(400, "文件为空")
    return bytes(buf)


@dataclass(frozen=True)
class Document:
    printer: object
    data: bytes
    name: str
    plates: tuple = ()
    media: str = ""
    identity: tuple = ()
    sha256: str = ""
    upload_info: dict | None = None
    slices: dict | None = None


class Uploads:
    def __init__(self):
        self.items = {}

    def put(self, document):
        if (len(self.items) >= 8 or len(document.data) +
                sum(len(doc.data) for doc, _ in self.items.values()) > LIMIT):
            raise HTTPException(409, "暂存空间已满，请关闭其他上传窗口或稍后再试")
        key = secrets.token_urlsafe(32)
        self.items[key] = (document, time.monotonic() + TTL)
        asyncio.get_running_loop().call_later(TTL, self.remove, key)
        return key

    def get(self, key, printer):
        item = self.items.get(key)
        if not item or item[0].printer is not printer or time.monotonic() >= item[1]:
            raise HTTPException(409, STALE)
        return item[0]

    def staged_files(self):
        """Metadata only for validated 3MFs. Never return tickets, photos or bytes."""
        now = time.monotonic()
        return [
            dict(sha256=doc.sha256, size=len(doc.data), device=doc.printer.info["id"],
                 printer=doc.printer.info["name"], filename=doc.name, plates=doc.plates, slices=doc.slices,
                 expires=time.time() + expires - now, expiresIn=expires-now, **doc.upload_info)
            for doc, expires in self.items.values()
            if expires > now and doc.plates and doc.upload_info
        ]

    def remove(self, key):
        self.items.pop(key, None)


class NoToolpath(HTTPException):
    def __init__(self):
        super().__init__(400, "没有找到已切片并带校验码的打印盘，请先切片并导出 G-code 3MF")


def inspect_project(data, filename):
    # Import here because the slicing provider also uses reprint validation.
    import bambu_slicer
    import model_mesh
    try:
        name = unquote(filename, errors="strict").strip()
        jobs.filename(name)
        sha = hashlib.sha256(data).hexdigest()
        if name.lower().endswith(".stl"):
            bambu_slicer.check_stl(data)
            return dict(project=True, filename=name, model="", plates=[1], sha256=sha)
        if not name.lower().endswith(".3mf") or not data.startswith(b"PK\x03\x04"):
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if any(n.lower().endswith((".gcode", ".gco", ".gcode.md5")) for n in z.namelist()):
                raise HTTPException(400, "切片或校验码不完整，请重新导出 G-code 3MF")
            config = bambu_slicer.check_project(data, None, archived=True)
            model = config["printer_model"]
            if not model.isprintable() or not 0 < len(model) <= 80:
                raise ValueError
            elements = model_mesh.model_settings(z).findall("plate")
            ids = [int(model_mesh.fields(el).get("plater_id", i))
                   for i, el in enumerate(elements, 1)] or [1]
            if len(ids) > 64 or not all(0 < i <= 9999 for i in ids):
                raise ValueError
            plates = [n for n, count in model_mesh.inspect(z, ids).items() if count]
            if not plates:
                raise HTTPException(400, "工程没有可识别的打印网格，请检查模型和打印盘")
        return dict(project=True, filename=name, model=model, plates=plates, sha256=sha)
    except bambu_slicer.Invalid as e:
        raise HTTPException(400, str(e)) from None
    except (*model_mesh.ERRORS, AttributeError):
        raise HTTPException(400, "无法读取工程，请检查模型文件") from None


def safe_name(stem, sha, *, internal=False):
    stem = re.sub(r"(?:\.gcode)?\.3mf$", "", stem, flags=re.I)
    digest = sha[:8]
    stem = re.sub(r"-" + digest + r"$", "", stem, flags=re.I)
    stem = re.sub(r"[^\w.-]+", "_", stem).strip(".-")[:100] or "Print"
    if internal:
        # Internal storage accepts at most 80 ASCII basename characters.
        stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_-")[:46] or "Print"
        return f"{stem}-{sha[8:32]}-{digest}.gcode.3mf"
    return f"{stem}-{digest}.gcode.3mf"


def inspect_file(printer, data, filename, *, source="web"):
    """Index only complete plate names. Never extract the uploaded ZIP to disk."""
    try:
        stem = unquote(filename, errors="strict").strip()
        if not re.fullmatch(r".+\.3mf", stem, re.I):
            raise HTTPException(400, "请选择已切片的 .3mf 文件")
        original = jobs.filename(stem)
        sha = hashlib.sha256(data).hexdigest()
        name = safe_name(stem, sha)
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            members = z.infolist()
            if (len(members) > 2048 or sum(m.file_size for m in members) > 512 * 1024**2
                    or len({m.filename.casefold() for m in members}) != len(members)):
                raise ValueError
            for m in members:
                if (m.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or m.flag_bits & 1 or stat.S_ISLNK(m.external_attr >> 16)
                        or m.orig_filename != m.filename or len(m.filename) > 512
                        or "\\" in m.filename or ":" in m.filename or not m.filename.isprintable()
                        or any(part in ("", ".", "..") for part in m.filename.rstrip("/").split("/"))):
                    raise ValueError
            plates = sorted(int(match[1]) for path in z.namelist()
                            if (match := re.fullmatch(r"Metadata/plate_([1-9]\d{0,3})\.gcode", path))
                            and path + ".md5" in z.NameToInfo)
            if not plates:
                raise NoToolpath()
            if len(plates) > 64:
                raise ValueError
            xml = jobs.member(z, "Metadata/slice_info.config", 524288).decode("utf-8-sig")
            if "<!" in xml or "\0" in xml:
                raise ValueError
            root = ET.fromstring(xml)
            project = json.loads(jobs.member(z, "Metadata/project_settings.config", 2 * 1024**2))
            model = project["printer_model"]
            if not isinstance(model, str) or not 0 < len(model) <= 80 or not model.isprintable():
                raise ValueError
            slices = describe_plates(z, plates, project, root)
            if printer is None:
                # Library imports have no target. Recheck compatibility when staging for print.
                for n in plates:
                    path = f"Metadata/plate_{n}.gcode"
                    expected = jobs.member(z, path + ".md5", 128).decode("ascii").strip().lower()
                    if not 0 < z.getinfo(path).file_size <= 32 * 1024**2:
                        raise ValueError
                    digest = hashlib.md5(usedforsecurity=False)
                    with z.open(path) as stream:
                        while chunk := stream.read(262144):
                            digest.update(chunk)
                    if digest.hexdigest() != expected:
                        raise HTTPException(400, f"第 {n} 盘切片校验失败，请重新导出")
                return Document(None, data, original, tuple(plates), sha256=sha), model
        profile = runtime(printer)
        if model.removeprefix("Bambu Lab ") != profile.model.removeprefix("Bambu Lab "):
            raise HTTPException(409, f"此文件为 {model} 切片，当前设备为 {profile.model}。请切换设备或重新切片")
        if len(project["nozzle_diameter"]) != (2 if supports(profile, "dual") else 1):
            raise HTTPException(409, "切片喷嘴数量与目标机型不符")
        info = dict(source=source, original=original, uploaded=time.time())
        return Document(printer, data, name, tuple(plates), sha256=sha, upload_info=info,
                        slices=slices), model
    except HTTPException:
        raise
    except (LookupError, ArithmeticError, AttributeError, TypeError, RuntimeError, ValueError,
            OSError, EOFError, zlib.error, ET.ParseError, zipfile.BadZipFile):
        raise HTTPException(400, BAD_UPLOAD) from None


def check_metadata(project, fields, used, header):
    """Reject conflicting slicer settings, including in the selected G-code header."""
    values = {}
    for key, value in re.findall(
        rb"^;[ \t]+(\w+)[ \t]*=[ \t]*([^\r\n]*)", header, re.M
    ):
        key = key.decode("ascii")
        if key not in {"printer_model", "curr_bed_type", "filament_type", "filament_ids",
                       "filament_colour", "nozzle_diameter", "physical_extruder_map", "filament_map"}:
            continue
        value = value.decode().strip()
        if values.setdefault(key, value) != value:
            raise ValueError
    for key in ("printer_model", "curr_bed_type"):
        if key in values and values[key] != project[key]:
            raise ValueError
    for key in ("nozzle_diameter", "physical_extruder_map"):
        if key in values and [float(v) for v in values[key].split(",")] != [
            float(v) for v in project[key]
        ]:
            raise ValueError
    for index, item in used.items():
        if not item["profile"] or len(item["profile"]) > 64:
            raise ValueError
        for key in ("filament_type", "filament_ids", "filament_colour"):
            source = project.get(key)
            if not isinstance(source, list):
                raise ValueError
            required = source[index].strip().upper()
            if key in values and values[key].split(";")[index].strip().upper() != required:
                raise ValueError
            if key == "filament_ids" and required != item["profile"].upper():
                raise ValueError
            if key == "filament_colour" and (
                not re.fullmatch(r"#[A-F0-9]{6}(?:[A-F0-9]{2})?", required)
                or (item["color"] and required[1:7] != item["color"])
            ):
                raise ValueError
        if "filament_map" in values:
            tool = int(values["filament_map"].split(",")[index])
            if tool != int(fields["filament_maps"].split()[index]):
                raise ValueError

def inspect_library(data, filename):
    try:
        name = unquote(filename, errors="strict").strip()
    except UnicodeError:
        raise HTTPException(400, "文件名编码无效") from None
    if (not name or name in (".", "..") or not name.isprintable() or len(name.encode()) > 255
            or "/" in name or chr(92) in name):
        raise HTTPException(400, "文件名无效")
    if not name.lower().endswith((".stl", ".3mf")):
        suffix = name.rpartition(".")[2] if "." in name else ""
        kind = suffix.upper() if re.fullmatch("[a-zA-Z0-9]{1,15}", suffix) else "文件"
        return dict(project=False, attachment=True, filename=name, model=kind, plates=[],
                    sha256=hashlib.sha256(data).hexdigest())
    if name.lower().endswith(".stl"):
        return inspect_project(data, filename)
    try:
        doc, model = inspect_file(None, data, filename)
    except NoToolpath:
        return inspect_project(data, filename)
    return dict(project=False, filename=doc.name, sha256=doc.sha256, model=model, plates=doc.plates)
