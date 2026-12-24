"""Review and dispatch one immutable, device-bound plate, from history or an upload."""

import asyncio
import base64
import io
import zlib
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import time
import zipfile
from dataclasses import dataclass
from urllib.parse import quote
from xml.etree import ElementTree as ET

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

import bed_check
import feed_tracker
import jobs
import new_jobs
import photo_print
from filament_catalog import MATERIAL_NAMES
from photo import Photo
from device_templates import runtime, supports
from materials import color_fields, short_code
from print_history import ACTIVE, QueueConflict
from studio_plans import Conflict as StudioConflict
from slice_info import PLATES
from printers import Printer, external_label, normalize, nozzle_sources
from telemetry import flags, fresh_telemetry, integer, numeric

EXPIRED = "设备、耗材或任务状态已变化，请重新检查"
HOLD = "刚提交过打印请求，请先核对打印机，2 分钟内无法再次提交"
BAD_SLICE = "无法核对切片的机型、盘号或耗材，请重新切片"


def capable(printer):
    if not isinstance(printer, Printer):
        return False
    profile = runtime(printer)
    return profile.files in ("ftps", "internal") and not supports(profile, "noFeeder")


def matches_model(profile, plan):
    return plan["model"].removeprefix("Bambu Lab ") == profile.model.removeprefix("Bambu Lab ")


def archive_name(profile, obj):
    """Only non-addressable internal history entries need a verified copy."""
    name = obj.info["filename"]
    if profile.files != "internal" or re.fullmatch(r"[\w-][\w.-]{0,199}\.gcode\.3mf", name):
        return None
    return new_jobs.safe_name(name, obj.info["sha256"], internal=True)


def valid_filename(profile, obj):
    if profile.files != "internal":
        return True
    try:
        jobs.filename(obj.info["filename"].removesuffix(".gcode.3mf"))
    except ValueError:
        return False
    return bool(re.fullmatch(r"[0-9a-f]{64}", obj.info["sha256"]))


def color_info(profile, value, code=None):
    if not isinstance(value, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", value):
        return dict(color=None)
    rgba = value.lstrip("#").upper()
    if rgba[6:] == "00":
        return dict(color=None)
    official = color_fields(dict(profile=profile, color=rgba[:6], colorCode=code))
    return dict(color=rgba[:6], colorName=official.get("colorName"))


def slice_plan(obj, *, uploaded=False):
    """Use the archived plate's filament IDs, never the display order or current slot."""
    plate = obj.info["plate"]
    if type(plate) is not int or not 1 <= plate <= 9999 or obj.info["size"] > jobs.LIMIT:
        raise ValueError
    with zipfile.ZipFile(obj.buf) as z:
        names = z.namelist()
        if len(set(names)) != len(names) or not 0 < z.getinfo(obj.path).file_size <= 256 * 1024**2:
            raise ValueError
        raw = jobs.member(z, "Metadata/slice_info.config", 524288)
        if b"<!" in raw:
            raise ValueError
        project = json.loads(jobs.member(z, "Metadata/project_settings.config", 2 * 1024**2))
        # Verify the exact plate against the slicer's checksum as well as the archive SHA-256.
        expected = jobs.member(z, obj.path + ".md5", 128).decode("ascii").strip().lower()
        with z.open(obj.path) as gcode:
            md5 = hashlib.md5(usedforsecurity=False)
            header = gcode.read(256 * 1024)
            md5.update(header)
            while chunk := gcode.read(256 * 1024):
                md5.update(chunk)
        if md5.hexdigest() != expected:
            raise ValueError
    plates = []
    for element in ET.fromstring(raw).findall(".//plate"):
        fields = {m.get("key"): m.get("value") for m in element.findall("metadata")}
        if fields.get("index") == str(plate):
            plates.append((element, fields))
    element, fields = plates[0]
    if len(plates) != 1 or fields.get("outside", "false").lower() != "false":
        raise ValueError
    model = project["printer_model"]
    bed = project["curr_bed_type"]
    if not all(isinstance(s, str) and 0 < len(s.strip()) <= 80 for s in (model, bed)):
        raise ValueError
    diameters = [numeric(v, 0.1, 2) for v in fields["nozzle_diameters"].split(",")]
    if (len(diameters) not in (1, 2) or None in diameters
            or diameters != [numeric(v, 0.1, 2) for v in project["nozzle_diameter"]]):
        raise ValueError
    types = project["filament_type"]
    if not isinstance(types, list) or not 1 <= len(types) <= 32:
        raise ValueError
    dual = len(diameters) == 2
    physical = [int(v) for v in project["physical_extruder_map"]] if dual else [0]
    if sorted(physical) != list(range(len(diameters))):
        raise ValueError
    maps = fields.get("filament_maps", "").split()
    # The tool IDs in the plate start at one; MQTT addresses physical extruders.
    nozzles = {tool: diameters[i] for i, tool in enumerate(physical)}
    used = {}
    for item in element.findall("filament"):
        index = int(item.get("id")) - 1
        kind = item.get("type", "").strip().upper()
        if not 0 <= index < len(types) or index in used or not 0 < len(kind) <= 32:
            raise ValueError
        if types[index].strip().upper() != kind:
            raise ValueError
        logical = int(maps[index]) - 1 if dual else 0
        if not 0 <= logical < len(physical):
            raise ValueError
        tool = physical[logical]
        if (item.get("nozzle_diameter") is not None
                and numeric(item.get("nozzle_diameter"), 0.1, 2) != nozzles[tool]):
            raise ValueError
        grams = numeric(item.get("used_g"), 0, 100000)
        if grams is None:
            raise ValueError
        if grams == 0 and numeric(item.get("used_m"), 0, 100000) == 0:
            continue
        profile = item.get("tray_info_idx", "")
        if uploaded and not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", item.get("color", "")):
            raise ValueError
        used[index] = dict(index=index, type=kind, profile=profile, tool=tool,
                           materialName=MATERIAL_NAMES.get(profile, kind),
                           grams=grams, **color_info(profile, item.get("color")))
    if not used or len(used) > 16:
        raise ValueError
    if uploaded:
        new_jobs.check_metadata(project, fields, used, header)
    return dict(model=model, bed=PLATES.get(bed, bed), nozzles=nozzles,
                count=len(types), filaments=[used[i] for i in sorted(used)])


def load_slice(history, record, device, entry=None, document=None, plate=None):
    try:
        if document is not None:
            if plate not in document.plates:
                raise HTTPException(400, "请选择文件中已切片的打印盘")
            obj = jobs.Archive(io.BytesIO(document.data), document.name, plate)
            obj.upload_info = document.upload_info
        elif record is None:
            obj = history.queued_upload(device, entry)
        else:
            obj = history.archived(record, device=device)
        return obj, slice_plan(obj, uploaded=record is None and not getattr(obj, "studio_history", False))
    except (KeyError, IndexError):
        raise HTTPException(409, BAD_SLICE) from None
    except LookupError:
        raise HTTPException(404, "找不到这台设备已结束的归档任务") from None
    except sqlite3.Error:
        raise HTTPException(503, "无法读取打印记录，请稍后再试") from None
    except (ValueError, TypeError, AttributeError, OSError, RuntimeError, OverflowError,
            EOFError, zlib.error, ET.ParseError, zipfile.BadZipFile):
        raise HTTPException(409, BAD_SLICE) from None


def supplies(data, profile):
    """Normal AMS slots plus the X2D's explicitly configured external holders."""
    dual = supports(profile, "dual")
    ams = data.get("ams") or {}
    present = flags(ams.get("tray_exist_bits"))
    reading = flags(ams.get("tray_reading_bits", "0"))
    slots, identities = {}, []

    def add(slot, label, tray, tool):
        kind = (tray.get("tray_type") or "").strip().upper()
        if not kind or len(kind) > 32 or tool not in (0, 1):
            return
        if slot in slots:
            raise ValueError
        code = tray.get("tray_info_idx") or ""
        info = color_info(code, tray.get("tray_color"), short_code(code, tray.get("tray_id_name")))
        slots[slot] = dict(id=slot, label=label, type=kind, profile=code, tool=tool, **info)
        # Do not retain or return a spool's private identifiers.
        identities.append((slot, tray.get("tag_uid"), tray.get("tray_uuid"), tray.get("tray_color")))

    for unit in ams.get("ams") or []:
        uid = integer(unit.get("id"), 3)
        if uid is None or present is None or reading is None:
            continue
        tool = 0
        if dual:
            info = flags(unit.get("info"))
            if info is None:
                continue
            tool = (info >> 8) & 15
        for tray in unit.get("tray") or []:
            pos = integer(tray.get("id"), 3)
            if pos is None:
                continue
            slot = uid * 4 + pos
            if not present & (1 << slot) or reading & (1 << slot):
                continue
            kind = "AMS Lite" if supports(profile, "amsLite") else "AMS"
            add(slot, f"{kind} {uid + 1} · {pos + 1}", tray, tool)
    if dual:
        external = data.get("vir_slot") or []
        legacy = data.get("vt_tray")
        if not external and legacy:
            unit = integer(legacy.get("id"), 255)
            feeds = nozzle_sources(data.get("device", {}).get("extruder") or {})
            if unit in (254, 255) and feeds.get((unit, 0)) == 256 - unit:
                external = [legacy]
        for tray in external:
            if not tray:
                continue
            slot = integer(tray.get("id"), 255)
            if slot in (254, 255):
                add(slot, external_label(slot), tray, 255 - slot)
    stamp = hashlib.sha256(json.dumps([slots, identities], sort_keys=True).encode()).digest()
    return slots, stamp


def inspect_locked(printer, plan):
    """Caller holds the printer lock, including across the final check and publish."""
    data = printer.data
    profile = runtime(printer)
    reasons = []
    fresh = (printer.connected and printer.client.verified
             and fresh_telemetry(printer) and "gcode_state" in data)
    if not fresh:
        reasons.append("打印机离线或状态已过期，请连接后重新检查")
        data = {}
    snapshot = normalize(data, profile)
    readings = snapshot["readings"]
    dual = supports(profile, "dual")
    if not matches_model(profile, plan):
        reasons.append("切片机型与打印机不符，请重新切片")
    if fresh:
        if snapshot["state"] in ACTIVE:
            reasons.append("打印机正在执行任务，暂时无法立即开印")
        elif snapshot["state"] not in {"IDLE", "FINISH", "CANCELLED"} or snapshot["errors"]:
            reasons.append("请先在打印机上处理异常并确认设备已空闲")
        if data.get("upgrade_state", {}).get("status") not in (None, "IDLE", "SUCCESS"):
            reasons.append("请确认打印机已完成固件更新")
        if (integer(data.get("ams_status", 0)) is None
                or int(data.get("ams_status", 0)) >> 8 not in (0, 3)
                or readings.get("rfid") == "读取中"):
            reasons.append("供料系统正忙，请稍后重新检查")
        if profile.files == "ftps" and data.get("sdcard") is not True:
            reasons.append("未检测到打印机存储卡，请检查后再试")
        current = {n["index"] if dual else 0: n["diameter"] for n in readings["nozzles"]}
        if (len(current) != len(readings["nozzles"]) or set(current) != set(plan["nozzles"])
                or None in current.values() or len(current) != (2 if dual else 1)):
            reasons.append("无法核对所有喷嘴的直径，请检查设备和切片设置")
        else:
            for tool, required in plan["nozzles"].items():
                if current[tool] != required:
                    label = f"喷嘴 {tool + 1}" if dual else "喷嘴"
                    reasons.append(f"{label}当前为 {current[tool]:g} mm，切片需要 {required:g} mm，请更换喷嘴或重新切片")
    slots, spool_stamp = supplies(data, profile)
    # Remaining estimates are display data, not part of the spool identity stamp.
    if dual:
        levels = {tray["label"]: tray.get("remaining") for tray in snapshot["materials"]}
        for slot in slots.values():
            level = levels.get(slot["label"])
            if level is not None:
                slot["remaining"] = level
    rows, taken = [], set()
    for item in plan["filaments"]:
        choices = [s for s in slots.values() if s["type"] == item["type"] and s["tool"] == item["tool"]]
        if fresh and not choices:
            tool = f"喷嘴 {item['tool'] + 1} " if dual else ""
            reasons.append(f"{tool}未找到可用的 {item['type']} 耗材")
        # A different color always requires a deliberate choice.
        match = next((s["id"] for s in choices
                      if item["color"] and s["color"] == item["color"] and s["id"] not in taken
                      and (not item["profile"] or s["profile"] == item["profile"])), None)
        if match is not None:
            taken.add(match)
        row = item | dict(choices=choices, suggested=match)
        if dual and item["color"] and not any(s["color"] == item["color"] for s in choices):
            other = next((s for s in slots.values()
                          if s["type"] == item["type"] and s["tool"] != item["tool"]
                          and s["color"] == item["color"]), None)
            if other:
                row["otherNozzle"] = dict(label=other["label"], number=other["tool"] + 1)
        rows.append(row)
    stamp = (printer.job_generation, printer.host, printer.client.serial, printer.info["name"],
             profile, spool_stamp, tuple((n["index"], n["material"], n["diameter"])
                                         for n in readings["nozzles"]))
    return rows, list(dict.fromkeys(reasons)), stamp


def inspect(printer, plan):
    try:
        return inspect_locked(printer, plan)
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
        raise HTTPException(409, "设备上报不完整，无法核对喷嘴和耗材") from None


def transfer(printer, obj, *, uploaded=False, deadline=None):
    internal = runtime(printer).files == "internal"
    target = None if uploaded else archive_name(runtime(printer), obj)
    if internal and not uploaded and target is None:
        # A history start references the on-machine path, not the transient upload cache.
        name = obj.info["filename"]
        try:
            copy = jobs.fetch(printer, name, obj.info["plate"])
            if copy.info["sha256"] != obj.info["sha256"]:
                raise ValueError
        except Exception:
            raise HTTPException(409, "机内原文件缺失或与归档不符，未启动打印。可下载原文件后使用切片软件发送") from None
    else:
        upload = jobs.upload_internal if internal else jobs.upload_copy
        started = time.monotonic()
        try:
            if target:
                name = jobs.upload_internal(printer, obj, archive_name=target, deadline=deadline)
                if name != target:
                    raise jobs.TransferError("verify", "mismatch")
            else:
                name = upload(printer, obj, deadline=deadline)
        except Exception as exc:
            failure = exc if isinstance(exc, jobs.TransferError) else jobs.TransferError("upload", "failed")
            logging.getLogger("uvicorn.error").warning(
                "Print transfer stopped before publish: storage=%s stage=%s reason=%s bytes=%d seconds=%.1f",
                "internal" if internal else "card", failure.stage, failure.reason,
                obj.info["size"], time.monotonic() - started,
            )
            raise failure from None
    return name, ("file:///userdata/model/history/" if internal else "file:///sdcard/") + name


def transfer_response(exc):
    stage = {"upload": "写入切片", "readback": "回读切片", "verify": "校验切片"}[exc.stage]
    hint = {
        "expired": f"{stage}时清床确认已过期，请重新核对打印板和耗材",
        "timeout": f"{stage}时连接超时，请检查打印机网络",
        "tls": f"{stage}时加密连接失败，请检查设备连接",
        "refused": f"打印机拒绝{stage}，请检查访问权限和存储空间",
        "mismatch": "回读的文件与原切片不一致，请检查打印机存储",
        "failed": f"{stage}失败，请检查打印机连接和存储",
    }[exc.reason]
    return JSONResponse(status_code=502, content=dict(
        code="transfer_failed", sent=False, stage=exc.stage, reason=exc.reason,
        detail=f"未发送开印指令。{hint}。",
    ))


def command_for(plan, slots, path, name, url, sequence):
    flat = [-1] * plan["count"]
    mapping = [dict(ams_id=255, slot_id=255) for _ in flat]
    for item, slot in zip(plan["filaments"], slots, strict=True):
        pos = item["index"]
        if slot in (254, 255):
            mapping[pos] = dict(ams_id=slot, slot_id=0)
        else:
            flat[pos] = slot
            mapping[pos] = dict(ams_id=slot // 4, slot_id=slot % 4)
    return dict(
        sequence_id=sequence, command="project_file", param=path, url=url,
        file=name, md5="", subtask_name=name.removesuffix(".gcode.3mf"),
        profile_id="0", project_id="0", subtask_id="0", task_id="0",
        bed_type="auto", bed_leveling=True, flow_cali=True, vibration_cali=True,
        layer_inspect=True, timelapse=False, use_ams=any(x >= 0 for x in flat),
        ams_mapping=flat, ams_mapping2=mapping,
    )


@dataclass
class Ticket:
    record: int | None
    printer: Printer
    digest: str
    plate: int
    filename: str
    stamp: tuple
    expires: float
    plan: dict
    mcp: bool
    consent: str | None
    archive_copy: str | None = None
    check: bed_check.Check | None = None
    entry: int | None = None
    upload: str | None = None
    studio: dict | None = None


class Reprints:
    """Queue entries carry no authority to start. Each launch needs a fresh ticket."""

    def __init__(self, history, printers, lock, photos=None):
        self.photos = photos or bed_check.Photos(None, {"devices": []})
        self.history = history
        self.printers = printers
        self.lock = lock
        self.tickets = {}
        self.uploads = new_jobs.Uploads()
        self.library_saved = None
        self.shared = self.studio = None
        self.busy = set()
        self.dispatching = {}
        if history is not None:
            history.launches = self
        self.readers = asyncio.Semaphore(2)

    def device(self, device):
        if self.lock.locked() or device in self.busy:
            raise HTTPException(409, "正在处理另一项操作，请稍后重新检查")
        printer = next((p for p in self.printers if p.info["id"] == device), None)
        if printer is None:
            raise HTTPException(404, "找不到目标设备")
        return printer

    def standalone_photo(self, doc):
        """Keep the send fence if the process dies or the IPP reply is lost."""
        from shared_devices import fingerprint
        physical = fingerprint(dict(ipp_uuid=doc.identity[1]))
        if not physical or not self.history or self.history.error:
            raise HTTPException(503, "暂时无法核验照片打印机或保存发送记录，未发送照片")
        try:
            attempt = self.history.reserve_photo(physical, hashlib.sha256(doc.data).hexdigest(), doc.media)
        except QueueConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "暂时无法保存发送记录，未发送照片") from None
        try:
            reply = photo_print.start(doc)
        except HTTPException:
            # start raises only before submission. Uncertain outcomes are
            # normal return values; never clear their durable fence.
            self.history.photo_result(attempt, None)
            raise
        if reply.get("status") == "accepted":
            if type(reply.get("job")) is not int or not 0 < reply["job"] <= 2147483647:
                return dict(status="uncertain")
            try:
                self.history.photo_result(attempt, reply["job"])
            except (sqlite3.Error, OSError):
                return dict(status="uncertain")
        return reply

    def check_device(self, device):
        if not self.history or self.history.error:
            raise HTTPException(503, "历史记录暂不可用")
        printer = self.device(device)
        if not capable(printer):
            raise HTTPException(404, "当前设备不支持打印任务")
        return printer

    @staticmethod
    def queueable(p, obj, plan):
        profile = runtime(p)
        return matches_model(profile, plan) and valid_filename(profile, obj)

    async def stage_slice(self, printer, raw, filename, source="web", *, plate=None):
        doc, model = await asyncio.to_thread(new_jobs.inspect_file, printer, raw, filename, source=source)
        if self.check_device(printer.info["id"]) is not printer:
            raise HTTPException(409, EXPIRED)
        if plate is not None and plate not in doc.plates:
            raise HTTPException(400, "原件中没有选中的打印盘")
        return dict(upload=self.uploads.put(doc), model=model, plates=doc.plates, sha256=doc.sha256)

    async def read_plate(self, printer, record, entry, upload, plate):
        doc = self.uploads.get(upload, printer) if upload else None
        return await asyncio.to_thread(load_slice, self.history, record, printer.info["id"],
                                       entry, doc, plate)

    @staticmethod
    def queued_fields(obj, record):
        seconds = obj.info.get("seconds")
        task = obj.info["filename"].removesuffix(".gcode.3mf")
        if record is None:
            task = task.removesuffix("-" + obj.info["sha256"][:8])
        return dict(record=record, task=task, plate=obj.info["plate"],
                    seconds=seconds if seconds and seconds > 0 else None)

    @staticmethod
    def require_fit(printer, obj, plan):
        # Queueing does not require idle hardware or a cleared plate. A move
        # still has to match the actual model and all installed tool diameters.
        if not Reprints.queueable(printer, obj, plan):
            raise QueueConflict("切片与目标机型不符，请重新切片")
        with printer.lock:
            if not printer.connected or not printer.client.verified or not fresh_telemetry(printer):
                raise QueueConflict("暂时无法核对目标设备的喷嘴")
            profile = runtime(printer)
            nozzles = normalize(printer.data, profile)["readings"]["nozzles"]
            dual = supports(profile, "dual")
            tools = {n["index"] if dual else 0: n["diameter"] for n in nozzles}
            if (tools != plan["nozzles"] or len(nozzles) != len(tools)
                    or len(tools) != (2 if dual else 1)):
                raise QueueConflict("目标设备的喷嘴与切片不符，原队列已保留")

    async def change_queue(self, device, revision, action, *, entry=None, entries=None, target=None,
                           target_revision=None, record=None, plate=None, upload=None, digest=None, op=None):
        intent = None
        if op is not None:
            if not self.studio:
                raise HTTPException(409, EXPIRED)
            intent, prior = self.studio.intent(device, op, dict(revision=revision, action=action, entry=entry,
                entries=entries, target=target, target_revision=target_revision, record=record, plate=plate,
                upload=upload, digest=digest))
            if prior:
                return dict(prior, **(dict(targetDevice=target) if target else {}))
        printer = self.check_device(device)
        dest = self.check_device(target) if target else printer
        changes = dict(entry=entry, entries=entries)
        if action in ("replaced", "moved"):
            queue = await asyncio.to_thread(self.history.queue_details, device)
            item = next((i for i in queue["items"] if i["id"] == entry), None)
            if queue["revision"] != revision or not item or not item["sha256"] or item.get("review"):
                raise QueueConflict("原队列项已变化或缺少切片，请先核对队列")
            expected = (item["sha256"], item["plate"])
            async with self.readers:
                if action == "moved":
                    obj, _ = await self.read_plate(printer, item["record"], entry, None, None)
                    if (obj.info["sha256"], obj.info["plate"]) != expected:
                        raise QueueConflict("原切片校验失败")
                    # A history path belongs to a specific printer. On the
                    # destination, persist a fully verified, self-contained copy.
                    doc, _ = await asyncio.to_thread(new_jobs.inspect_file, dest,
                                                     obj.buf.getvalue(), obj.info["filename"], source="mcp")
                    digest, plate = expected
                    obj, plan = await asyncio.to_thread(load_slice, self.history, None, target, None, doc, plate)
                    changes.update(target=target, target_revision=target_revision)
                else:
                    obj, plan = await self.read_plate(dest, record, None, upload, plate)
            if (obj.info["sha256"], obj.info["plate"]) != (digest, plate):
                raise QueueConflict("预检和待写入的切片哈希或盘号不一致")
            changes.update(add=self.queued_fields(obj, record), digest=digest, expected=expected,
                           upload=obj if record is None else None)
        if self.check_device(device) is not printer or (target and self.check_device(target) is not dest):
            raise HTTPException(409, EXPIRED)
        async with self.lock:
            if upload:
                self.uploads.get(upload, dest)
            if action in ("replaced", "moved"):
                self.require_fit(dest, obj, plan)
            if self.studio and self.studio.governed(device):
                update = action in ("replaced", "moved")
                result = await self.studio.edit(device, revision, action=action, entry=entry, entries=entries,
                    target=target, target_revision=target_revision, obj=obj if update else None,
                    plan=plan if update else None, record=record, op=op, intent=intent)
            else:
                result = await asyncio.to_thread(self.history.change_queue, device, revision, action, **changes)
            if upload:
                self.uploads.remove(upload)
            self.tickets = {k: v for k, v in self.tickets.items()
                            if not (v.printer is printer and v.entry is not None)
                            and not (upload and v.upload == upload)}
            return result

    async def edit_queue(self, device, revision, *, record=None, entry=None, position=None,
                         upload=None, plate=None, op=None):
        intent = None
        if op is not None:
            if not self.studio:
                raise HTTPException(409, EXPIRED)
            intent, prior = self.studio.intent(device, op, dict(revision=revision, entry=entry,
                position=position, record=record, upload=upload, plate=plate))
            if prior:
                return prior["queue"]
        printer = self.check_device(device)
        add = None
        if record is not None or upload:
            async with self.readers:
                obj, plan = await self.read_plate(printer, record, None, upload, plate)
            if not self.queueable(printer, obj, plan):
                raise HTTPException(409, "归档文件与设备不匹配，无法加入队列")
            add = self.queued_fields(obj, record)
        if self.check_device(device) is not printer:
            raise HTTPException(409, EXPIRED)
        async with self.lock:
            if upload:
                self.uploads.get(upload, printer)
            if self.studio and self.studio.governed(device):
                changed = await self.studio.edit(device, revision, entry=entry, position=position,
                    obj=obj if add else None, plan=plan if add else None, record=record, op=op, intent=intent)
                result = changed["queue"]
            else:
                result = await asyncio.to_thread(self.history.edit_queue, device, revision, add=add,
                                                 entry=entry, position=position, upload=obj if upload else None)
            if upload:
                self.uploads.remove(upload)
            return result

    async def prepare(self, device, record=None, entry=None, upload=None, plate=None, *, mcp=False):
        p = self.check_device(device)
        async with self.readers:
            if entry is not None:
                await asyncio.to_thread(self.history.check_first, device, entry, record)
            obj, plan = await self.read_plate(p, record, entry, upload, plate)
            pending = await asyncio.to_thread(self.history.reprint_pending, device)
        if self.check_device(device) is not p:
            raise HTTPException(409, EXPIRED)
        with p.lock:
            rows, reasons, stamp = inspect(p, plan)
        if pending:
            reasons.append(HOLD)
        if self.studio:
            try:
                self.studio.execution(device)
            except HTTPException as exc:
                # A user can still inspect the file or add it to the old
                # queue. Never mint an executable ticket before cutover.
                reasons.append(exc.detail)
        if not valid_filename(runtime(p), obj):
            reasons.append("机内文件名无法安全识别，请下载原文件后使用切片软件发送")
        token = None
        consent = self.photos.consent(p)
        extra = {}
        if upload:
            doc = self.uploads.get(upload, p)
            # Reuse the validated plate and upload's public slice summary. The
            # browser can inspect a busy printer's job without a start ticket.
            if not mcp:
                extra["preview"] = obj.info | {"slice": (doc.slices or {}).get(plate, {})}
            self.tickets = {k: v for k, v in self.tickets.items() if v.upload != upload}
        if not reasons:
            now = time.monotonic()
            self.tickets = {k: v for k, v in self.tickets.items() if v.expires > now}
            if len(self.tickets) >= 64:
                self.tickets.pop(next(iter(self.tickets)))
            token = secrets.token_urlsafe(32)
            self.tickets[token] = Ticket(record, p, obj.info["sha256"], obj.info["plate"],
                                         obj.info["filename"], stamp, now + 180, plan, mcp, consent,
                                         archive_copy=archive_name(runtime(p), obj) if record is not None else None,
                                         entry=entry, upload=upload)
            ticket = self.tickets[token]
            if self.studio and self.studio.governed(device):
                try:
                    ticket.studio = self.studio.prepare(p, entry)
                except (StudioConflict, QueueConflict):
                    self.tickets.pop(token, None)
                    raise
            if not await asyncio.to_thread(self.history.valid_ticket_source, device, ticket):
                self.tickets.pop(token, None)
                raise HTTPException(409, EXPIRED)
            if self.tickets.get(token) is not ticket:
                raise HTTPException(409, EXPIRED)
        image = None
        if record is None and obj.cover:
            image = "data:image/png;base64," + base64.b64encode(obj.cover).decode("ascii")
        return dict(token=token, saveBedPhotos=bool(consent), bedGuidance=bed_check.GUIDANCE,
                    reasons=reasons, printer=p.info["name"], bed=plan["bed"],
                    model=plan["model"], image=image,
                    canQueue=entry is None and self.queueable(p, obj, plan),
                    nozzles=[v for _, v in sorted(plan["nozzles"].items())],
                    filename=obj.info["filename"], plate=obj.info["plate"], sha256=obj.info["sha256"],
                    cover=obj.info["cover"],
                    seconds=obj.info.get("seconds"), grams=obj.info.get("grams"),
                    storage=runtime(p).files, filaments=rows, **extra)

    def recheck(self, ticket, device, plan, slots):
        p = ticket.printer
        if (time.monotonic() >= ticket.expires or p not in self.printers
                or p.info["id"] != device or self.history.error):
            raise HTTPException(409, EXPIRED)
        if slots is not None and (not ticket.check or time.monotonic() >= ticket.check.expires):
            raise HTTPException(409, bed_check.EXPIRED)
        rows, reasons, stamp = inspect(p, plan)
        if reasons or stamp != ticket.stamp:
            raise HTTPException(409, EXPIRED)
        if slots is None:
            return
        if len(slots) != len(rows) or any(
            slot not in {c["id"] for c in row["choices"]} for row, slot in zip(rows, slots)
        ):
            raise HTTPException(409, "所选耗材与切片材质或喷嘴不符，请重新选择")

    def ticket(self, token, mcp):
        ticket = self.tickets.get(token)
        if not ticket or time.monotonic() >= ticket.expires or ticket.mcp != mcp:
            raise HTTPException(409, "确认已失效，请重新检查")
        p = ticket.printer
        if self.check_device(p.info["id"]) is not p:
            raise HTTPException(409, EXPIRED)
        return ticket

    def saving(self, ticket):
        return bool(ticket.consent and self.photos.consent(ticket.printer) == ticket.consent)

    def forget(self, token, key):
        ticket = self.tickets.get(token)
        if ticket and ticket.check and ticket.check.key == key:
            ticket.check = None

    async def check_bed(self, token, mcp=False):
        ticket = self.ticket(token, mcp)
        p = ticket.printer
        device = p.info["id"]
        if bool(self.studio and self.studio.execution(device)) != bool(ticket.studio):
            raise HTTPException(409, EXPIRED)
        # Invalidate the previous image before the first await, even on a failed retake.
        check = ticket.check = bed_check.Check(min(ticket.expires, time.monotonic() + bed_check.TTL))
        asyncio.get_running_loop().call_at(check.expires, self.forget, token, check.key)
        if ticket.entry is not None:
            await asyncio.to_thread(self.history.check_first, device, ticket.entry, ticket.record)
        if ticket.upload:
            self.uploads.get(ticket.upload, p)
        with p.lock:
            self.recheck(ticket, device, ticket.plan, None)
        if not mcp or self.saving(ticket):
            await self.photos.capture(p, check)
        prediction = None
        if (not mcp and check.image and getattr(self.photos, "ai", None) and self.saving(ticket)):
            prediction = await self.photos.ai.assist(device, check.image)
        if self.ticket(token, mcp).check is not check:
            raise HTTPException(409, bed_check.EXPIRED)
        with p.lock:
            self.recheck(ticket, device, ticket.plan, None)
        saving = self.saving(ticket)
        result = check.describe(saving, mcp)
        if prediction and saving:
            result["prediction"] = prediction
        if not saving:
            check.image = None
        return result

    async def save_sample(self, ticket, check, label):
        if not check.image or not self.saving(ticket):
            return {}
        async with self.lock:
            if not self.saving(ticket):
                return {}
            origin = "queue" if ticket.entry else "upload" if ticket.upload else "history"
            try:
                warning = await asyncio.to_thread(
                    self.photos.add, ticket.printer.info["id"], check, label,
                    "mcp" if ticket.mcp else "web", origin, ticket.plate, ticket.plan["bed"],
                    dict(record=ticket.record, entry=ticket.entry, sha256=ticket.digest),
                )
            except (sqlite3.Error, OSError):
                warning = bed_check.NOT_SAVED
        return {"sampleWarning": warning} if warning else {"sampleSaved": True}

    async def label_bed(self, token, key, label):
        ticket = self.ticket(token, False)
        check = ticket.check
        if not check or not check.valid(key) or check.captured is None:
            raise HTTPException(409, bed_check.EXPIRED)
        # Negative / unclear labels never confirm a plate. An unclear view can
        # be followed by a separate, explicit in-person confirmation without an image.
        ticket.check = None
        result = {}
        if label == "uncertain":
            manual = ticket.check = bed_check.Check(check.expires)
            asyncio.get_running_loop().call_at(manual.expires, self.forget, token, manual.key)
            result = manual.describe(False, False)
        return result | await self.save_sample(ticket, check, label)

    async def start(self, token, slots, check, *, mcp=False):
        ticket = self.ticket(token, mcp)
        inspection = ticket.check
        if not inspection or not inspection.valid(check):
            raise HTTPException(409, bed_check.EXPIRED)
        p = ticket.printer
        device = p.info["id"]
        lease = None
        self.dispatching[device] = ticket
        self.busy.add(device)
        # Invalidate other tabs' confirmations before the first await.
        self.tickets = {k: v for k, v in self.tickets.items() if v.printer is not p}
        try:
            guarded = bool(self.studio and self.studio.execution(device))
            if guarded != bool(ticket.studio):
                raise HTTPException(409, EXPIRED)
            lease = self.studio.dispatch(ticket) if guarded else self.shared.lease(device) if self.shared else None
            if ticket.entry is not None:
                await asyncio.to_thread(self.history.check_first, device, ticket.entry, ticket.record)
            async with self.readers:
                obj, plan = await self.read_plate(p, ticket.record, ticket.entry, ticket.upload,
                                                  ticket.plate)
            if (obj.info["sha256"] != ticket.digest or obj.info["plate"] != ticket.plate
                    or obj.info["filename"] != ticket.filename
                    or (ticket.record is not None and archive_name(runtime(p), obj) != ticket.archive_copy)):
                raise HTTPException(409, EXPIRED)
            if await asyncio.to_thread(self.history.reprint_pending, device):
                raise HTTPException(409, HOLD)
            with p.lock:
                self.recheck(ticket, device, plan, slots)
            # A native MCP form confirms the physical bed, not the contents of the photo.
            sample = await self.save_sample(ticket, inspection, "pending" if mcp else "clear")
            if mcp and self.saving(ticket) and not inspection.image:
                sample["sampleWarning"] = "未取得新画面，未保存清床照片"
            if guarded:
                await lease.reserve(obj, plan, slots)
            elif lease:
                await lease.check("reserve")
            with p.lock:
                self.recheck(ticket, device, plan, slots)
            try:
                name, url = await asyncio.to_thread(
                    transfer, p, obj, uploaded=guarded or ticket.record is None,
                    deadline=min(inspection.expires, ticket.expires),
                )
            except jobs.TransferError as exc:
                # Only this phase can prove that the start command was never sent.
                return transfer_response(exc)
            if lease:
                await lease.check("check")
            await self.refresh_if_needed(ticket, device, plan, slots)
            if lease:
                # Don't reserve a queue item if a connection changed during the refresh.
                lease.ensure_peers()
            if self.lock.locked():
                raise HTTPException(409, EXPIRED)
            async with self.lock:
                with p.lock:
                    self.recheck(ticket, device, plan, slots)
                sequence = str(secrets.randbelow(900000000) + 100000000)
                command = command_for(plan, slots, obj.path, name, url, sequence)
                receipt = dict(sequence=sequence, status="sent")
                if guarded:
                    receipt["expected"] = {k: command[k] for k in ("subtask_name", "file", "param", "url")}
                if guarded:
                    await lease.consume(command)
                if not await asyncio.to_thread(self.history.note_send if guarded else self.history.reserve_reprint,
                                               device, None if guarded else ticket.entry,
                                               ticket.record, digest=ticket.digest,
                                               task=command["subtask_name"]):
                    raise HTTPException(409, HOLD)
                try:
                    if guarded:
                        # A process may have been paused after consuming the
                        # permit. Require a fresh quorum again before publish.
                        # A WAN round trip may also outlive the last idle
                        # report. Refresh telemetry only, before that final
                        # barrier. The five-second check below still applies.
                        await self.refresh_if_needed(ticket, device, plan, slots)
                        await lease.check("check")
                    # The peer set can change while we await fresh telemetry
                    # and the local queue reservation. No await before publish.
                    if lease:
                        lease.ensure_peers()
                    with p.lock:
                        self.recheck(ticket, device, plan, slots)
                        if not fresh_telemetry(p, state_limit=5):
                            raise HTTPException(409, EXPIRED)
                        if ticket.upload:
                            self.uploads.remove(ticket.upload)
                        if ticket.record is None:
                            p.job.remember_upload(obj, name)
                        try:
                            choice = feed_tracker.selection(plan, slots, supplies(p.data, runtime(p))[0],
                                                            getattr(p, "reports", None), ticket.digest, ticket.plate)
                        except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
                            choice = None
                        p.dispatch = receipt
                        receipt["sent_tick"] = time.monotonic()
                        if lease:
                            lease.sent = True
                        try:
                            sent = p.client.publish(f"device/{p.client.serial}/request",
                                                    json.dumps({"print": command}), qos=0, retain=False)
                            sent_ok = sent.rc == 0
                        except Exception:
                            sent_ok = False
                        if sent_ok and choice:
                            receipt["selected"] = (command["subtask_name"], time.time(), choice)
                        # Only a verified, nonce-bearing copy can identify a new
                        # run without trusting a user-chosen filename.
                        if (sent_ok and (guarded or ticket.record is None or runtime(p).files == "ftps")
                                and re.search(r"-R[0-9a-f]{12}-" + ticket.digest[:8] + r"\.gcode\.3mf$", name)):
                            receipt["proof"] = (command["subtask_name"],
                                                (ticket.digest, ticket.plate, plan["model"], time.time()))
                    if verified := receipt.get("proof"):
                        try:
                            await asyncio.to_thread(self.history.remember_transfer, device, *verified, choice)
                        except sqlite3.Error:
                            # Successful publish must never be retried on a history error.
                            logging.warning("Readback receipt only available for this session")
                except HTTPException:
                    await asyncio.to_thread(self.history.reject_dispatch, device, ticket.digest)
                    if ticket.entry is not None and not guarded:
                        await asyncio.to_thread(self.history.resolve_reprint, device,
                                                ticket.entry, "rejected")
                    raise
            status = await self.observe(p, receipt, command["subtask_name"]) if sent_ok else "uncertain"
            if status == "rejected":
                await asyncio.to_thread(self.history.reject_dispatch, device, ticket.digest)
            if ticket.record is None and status == "rejected":
                p.job.submitted = None
            result = dict(status=status, **sample)
            if guarded:
                try:
                    decision = await lease.resolve(status, receipt)
                    if decision:
                        result["queue"] = decision["queue"]
                    else:
                        result["status"] = "uncertain"
                except (StudioConflict, QueueConflict, HTTPException, sqlite3.Error, OSError):
                    result.update(status="uncertain", queueError=True)
            elif ticket.entry is not None:
                try:
                    result["queue"] = await asyncio.to_thread(self.history.resolve_reprint, device,
                                                              ticket.entry, status)
                except sqlite3.Error:
                    # Never report "not started" after publishing.
                    result["queueError"] = True
            return result
        finally:
            try:
                if lease:
                    await lease.close()
            finally:
                self.dispatching.pop(device, None)
                self.busy.discard(device)

    async def refresh_if_needed(self, ticket, device, plan, slots):
        # Long transfers must not rely on a pre-upload idle report. Only request
        # fresh telemetry, never retry the start command.
        p = ticket.printer
        with p.lock:
            self.recheck(ticket, device, plan, slots)
            if fresh_telemetry(p, state_limit=3):
                return
            client, generation = p.client, p.job_generation
            previous, requested, tick = p.state_tick, time.time(), time.monotonic()
            try:
                p.refresh()
            except (RuntimeError, OSError):
                raise HTTPException(409, EXPIRED) from None
        for _ in range(50):
            await asyncio.sleep(0.2)
            with p.lock:
                if (not p.connected or p.client is not client or not client.verified
                        or p.job_generation != generation or ticket.printer is not p or p not in self.printers):
                    break
                if (fresh_telemetry(p, state_limit=3) and p.state_tick > previous
                        and p.state_tick >= tick and p.state_updated >= requested):
                    self.recheck(ticket, device, plan, slots)
                    return
        raise HTTPException(409, "未收到最新设备状态，未启动打印，请重新检查")

    @staticmethod
    async def observe(p, receipt, task):
        for _ in range(40):
            with p.lock:
                if receipt["status"] == "rejected":
                    return "rejected"
                if (p.data.get("subtask_name") == task and p.data.get("gcode_state") in ACTIVE
                        and p.connected and p.client.verified and fresh_telemetry(p)
                        and p.state_tick >= receipt.get("sent_tick", 0)):
                    return "started"
                if receipt["status"] == "accepted":
                    return "accepted"
                if not p.connected:
                    break
            await asyncio.sleep(0.2)
        return "uncertain"


def download(data, name, *, attachment=False):
    # Legacy archives can carry an already suffixed long task name. Preserve
    # safe 3MF names without applying the narrower upload naming limits.
    if not isinstance(name, str) or not name or name in (".", "..") or (not attachment and not name.lower().endswith((".3mf", ".stl"))) or not name.isprintable() or any(
            char in name for char in "/\\"):
        name = "model.3mf"
    safe = quote(name, safe="")
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe}",
                             "X-Content-Type-Options": "nosniff"})


def register(admin, printers, history, lock, demo, photos):
    service = Reprints(history, printers, lock, photos)
    admin.state.job_uploads = service.uploads
    admin.state.reprints = service

    async def body(req, *shapes):
        if demo:
            raise HTTPException(403, "模拟模式不发送打印任务")
        raw = bytearray()
        async for block in req.stream():
            if len(raw) + len(block) > (4096 if req.url.path.endswith("/queue/change") else 2048):
                raise HTTPException(413, "请求过大")
            raw.extend(block)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = None
        if (isinstance(data, dict) and "op" in data and
                req.url.path.endswith(("/reprint/queue", "/reprint/queue/change"))):
            if (not isinstance(data["op"], str) or not re.fullmatch("[0-9a-f]{32}", data["op"])
                    or data.keys() - {"op"} not in shapes):
                raise HTTPException(400, "队列请求编号无效")
            return data
        if not isinstance(data, dict) or data.keys() not in shapes:
            raise HTTPException(400, "打印请求格式有误")
        return data

    bed_check.register(admin, photos, printers, lock, body)

    def valid_id(n):
        return type(n) is int and 0 < n < 2**63

    def valid_upload(data):
        return (isinstance(data.get("upload"), str) and 0 < len(data["upload"]) <= 64
                and valid_id(data.get("plate")) and data["plate"] <= 9999)

    @admin.post("/manage/jobs/upload")
    async def upload(req: Request, device: str, media: str = ""):
        if demo:
            raise HTTPException(403, "模拟模式不接收文件")
        printer = service.device(device)
        photo = isinstance(printer, Photo)
        if not photo:
            service.check_device(device)
        if service.readers.locked():
            raise HTTPException(409, "正在读取其他文件，请稍后再试")
        async with service.readers:
            raw = await new_jobs.read_upload(req, photo_print.LIMIT if photo else jobs.LIMIT)
            if photo:
                doc = await asyncio.to_thread(photo_print.prepare, printer, raw, media)
                info = dict(media=doc.media)
            else:
                name = req.headers.get("x-labtender-filename", "")
                mcp = req.scope.get("labtender.mcp")
                try:
                    return await service.stage_slice(printer, raw, name, source="mcp" if mcp else "web")
                except new_jobs.NoToolpath:
                    if mcp:
                        raise
                    return await asyncio.to_thread(new_jobs.inspect_project, raw, name)
            if service.device(device) is not printer:
                raise HTTPException(409, EXPIRED)
            return dict(upload=service.uploads.put(doc), **info)

    @admin.post("/manage/files/upload")
    @admin.post("/manage/files/projects")
    async def save_project(req: Request):
        if demo or not history or req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        if service.readers.locked():
            raise HTTPException(409, "正在读取其他文件，请稍后再试")
        async with service.readers:
            raw = await new_jobs.read_upload(req, jobs.LIMIT)
            library = req.url.path == "/manage/files/upload"
            parent = req.query_params.get("folder", "0") if library else "0"
            if not parent.isascii() or not parent.isdecimal() or len(parent) > 16:
                raise HTTPException(400, "目标文件夹无效")
            inspect = new_jobs.inspect_library if library else new_jobs.inspect_project
            info = await asyncio.to_thread(inspect, raw, req.headers.get("x-labtender-filename", ""))
            try:
                added = await asyncio.to_thread(history.save_project, raw, info, int(parent))
            except QueueConflict:
                raise HTTPException(409, "文件已在回收站，请先恢复") from None
            except sqlite3.Error:
                raise HTTPException(503, "未能保存文件，请检查存储空间") from None
            if added and service.library_saved:
                service.library_saved(info)
            return dict(added=added, sha256=info["sha256"], project=info["project"], attachment=bool(info.get("attachment")))

    @admin.post("/manage/jobs/paths")
    async def upload_paths(req: Request):
        data = await body(req, {"device", "upload", "plate"})
        if not isinstance(data["device"], str) or not valid_upload(data):
            raise HTTPException(400, "请选择有效的打印盘")
        device, key, plate = data["device"], data["upload"], data["plate"]
        printer = service.check_device(device)
        async with service.readers:
            obj, _ = await service.read_plate(printer, None, None, key, plate)
            # Temporary uploads must not populate the persistent archive cache.
            if not obj.info["paths"]:
                raise HTTPException(413, "切片路径过大")
            try:
                paths = await asyncio.to_thread(obj.paths)
            except (OSError, ValueError, zlib.error, zipfile.BadZipFile):
                raise HTTPException(409, "无法生成打印路径") from None
            service.uploads.get(key, service.check_device(device))
            return Response(paths, media_type="text/plain", headers={"Content-Encoding": "gzip"})

    @admin.get("/manage/files/queue/{device}/{entry}/download")
    async def queue_download(device: str, entry: int):
        if demo or not history or not valid_id(entry):
            raise HTTPException(404)
        try:
            async with service.readers:
                obj = await asyncio.to_thread(history.queued_upload, device, entry)
            return download(obj.buf.getvalue(), (obj.upload_info or {}).get("original") or obj.info["filename"])
        except (LookupError, QueueConflict, ValueError, zipfile.BadZipFile):
            raise HTTPException(404, "排队文件已移除或无法校验") from None
        except sqlite3.Error:
            raise HTTPException(503, "暂时无法读取排队文件") from None

    @admin.get("/manage/files/job/{device}/{job_id}/download")
    async def current_download(device: str, job_id: str):
        if demo:
            raise HTTPException(404)
        printer = service.device(device)
        # Only the exact running job already loaded by the preview. A stale
        # link must never trigger another read from a printer or pick a new job.
        if (not isinstance(printer, Printer) or not printer.job.current(printer, job_id)
                or not printer.job.archive):
            raise HTTPException(404, "当前任务已变化或切片尚未就绪")
        obj = printer.job.archive
        return download(obj.buf.getvalue(), obj.info["filename"])

    @admin.get("/manage/files/staged/{sha}/download")
    async def staged_download(sha: str):
        # Only this node’s validated live 3MFs. No handles, photos or cached peer files.
        if not demo and re.fullmatch("[a-f0-9]{64}", sha):
            for doc, expiry in service.uploads.items.values():
                if (doc.sha256 == sha and doc.plates and doc.upload_info and not doc.media
                        and expiry > time.monotonic() and doc.printer in printers):
                    return download(doc.data, doc.upload_info["original"])
        raise HTTPException(404, "暂存文件已失效")

    @admin.post("/manage/jobs/discard")
    async def discard(req: Request):
        data = await body(req, {"upload"})
        if not isinstance(data["upload"], str):
            raise HTTPException(400, "文件编号无效")
        service.uploads.remove(data["upload"])
        return {"ok": True}

    @admin.post("/manage/jobs/photo/start", status_code=202)
    async def print_photo(req: Request):
        data = await body(req, {"device", "upload", "confirmed"})
        device, key = data["device"], data["upload"]
        if (data["confirmed"] is not True or not isinstance(device, str) or not isinstance(key, str)):
            raise HTTPException(400, "请先确认照片和相纸")
        printer = service.device(device)
        if not isinstance(printer, Photo):
            raise HTTPException(404, "请选择照片打印机")
        doc = service.uploads.get(key, printer)
        service.uploads.remove(key)
        async with lock:
            if printer not in printers:
                raise HTTPException(409, EXPIRED)
            if service.studio and service.studio.execution(device):
                try:
                    return await service.studio.photo(doc)
                except (QueueConflict, StudioConflict) as exc:
                    raise HTTPException(409, str(exc)) from None
            return await asyncio.to_thread(service.standalone_photo, doc)

    @admin.post("/manage/reprint/queue")
    async def edit_queue(req: Request):
        base = {"device", "revision"}
        data = await body(req, base | {"record"}, base | {"entry"}, base | {"entry", "position"},
                          base | {"upload", "plate"})
        if (not isinstance(data["device"], str) or type(data["revision"]) is not int
                or not 0 <= data["revision"] < 2**63 - 1
                or not (valid_id(data.get("record", data.get("entry"))) or valid_upload(data))
                or ("position" in data and type(data["position"]) is not int)):
            raise HTTPException(400, "队列请求格式有误")
        try:
            return await service.edit_queue(**data)
        except (QueueConflict, StudioConflict) as exc:
            raise HTTPException(409, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, "无法更新打印队列") from None

    @admin.post("/manage/reprint/queue/change")
    async def change_queue(req: Request):
        if not req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        base = {"device", "revision", "action"}
        one = base | {"entry"}
        move = one | {"target", "target_revision"}
        replace = one | {"digest", "plate"}
        order = base | {"entries"}
        data = await body(req, one, order, move, replace | {"upload"}, replace | {"record"})
        def version(v):
            return type(v) is int and 0 <= v < 2**63 - 1
        def device(v):
            return isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", v)
        keys = data.keys() - {"op"}
        action = data["action"]
        valid = device(data["device"]) and version(data["revision"])
        if keys == order:
            ids = data["entries"]
            valid = valid and action == "reordered" and isinstance(ids, list) and 0 < len(ids) <= 100 and all(map(valid_id, ids))
        else:
            valid = valid and valid_id(data["entry"])
            if keys == one:
                valid = valid and action == "removed"
            elif keys == move:
                valid = (valid and action == "moved" and device(data["target"])
                         and data["target"] != data["device"] and version(data["target_revision"]))
            else:
                valid = (valid and action == "replaced" and valid_id(data["plate"]) and data["plate"] <= 9999
                         and isinstance(data["digest"], str) and re.fullmatch("[a-f0-9]{64}", data["digest"])
                         and (valid_id(data.get("record")) or valid_upload(data)))
        if not valid:
            raise HTTPException(400, "队列请求格式有误")
        try:
            return await service.change_queue(**data)
        except (QueueConflict, StudioConflict) as exc:
            raise HTTPException(409, str(exc)) from None
        except (KeyError, TypeError, ValueError, AttributeError, sqlite3.Error):
            raise HTTPException(503, "无法核对或保存排队任务，请先读取队列") from None

    @admin.post("/manage/reprint/prepare")
    async def prepare(req: Request):
        data = await body(req, {"device", "record"}, {"device", "record", "entry"},
                          {"device", "upload", "plate"})
        if (not isinstance(data["device"], str)
                or not (valid_id(data.get("record")) or valid_upload(data)
                        or ("entry" in data and data["record"] is None))
                or ("entry" in data and not valid_id(data["entry"]))):
            raise HTTPException(400, "请选择有效的切片任务")
        try:
            return await service.prepare(**data, mcp=bool(req.scope.get("labtender.mcp")))
        except (QueueConflict, StudioConflict) as exc:
            raise HTTPException(409, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, "无法核对打印记录，请稍后再试") from None

    @admin.post("/manage/reprint/bed")
    async def check_bed(req: Request):
        data = await body(req, {"token"})
        if not isinstance(data["token"], str):
            raise HTTPException(400, "请先核对打印任务")
        try:
            return await service.check_bed(data["token"], bool(req.scope.get("labtender.mcp")))
        except (QueueConflict, StudioConflict) as exc:
            raise HTTPException(409, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, "无法核对打印队列") from None

    @admin.post("/manage/reprint/bed/discard")
    async def discard_check(req: Request):
        data = await body(req, {"token", "check"})
        if not all(isinstance(v, str) for v in data.values()) or req.scope.get("labtender.mcp"):
            raise HTTPException(400, "核对编号无效")
        service.forget(data["token"], data["check"])
        return {"ok": True}

    @admin.post("/manage/reprint/bed/label")
    async def label_bed(req: Request):
        data = await body(req, {"token", "check", "label"})
        if (not isinstance(data["token"], str) or not isinstance(data["check"], str)
                or data["label"] not in ("occupied", "uncertain") or req.scope.get("labtender.mcp")):
            raise HTTPException(400, "请选择本次核对的打印板状态")
        return await service.label_bed(data["token"], data["check"], data["label"])

    @admin.post("/manage/reprint/start", status_code=202)
    async def start(req: Request):
        data = await body(req, {"token", "slots", "check", "cleared", "confirmed"})
        slots = data["slots"]
        if (data["cleared"] is not True or not isinstance(data["check"], str)
                or data["confirmed"] is not True or not isinstance(data["token"], str)
                or not isinstance(slots, list) or not 1 <= len(slots) <= 16
                or any(type(n) is not int or not 0 <= n <= 255 for n in slots)):
            raise HTTPException(400, "请确认打印板已清空、耗材槽位正确")
        try:
            return await service.start(data["token"], slots, data["check"],
                                       mcp=bool(req.scope.get("labtender.mcp")))
        except (QueueConflict, StudioConflict) as exc:
            raise HTTPException(409, str(exc)) from None
        except sqlite3.Error:
            raise HTTPException(503, "无法写入打印记录，未启动打印") from None
