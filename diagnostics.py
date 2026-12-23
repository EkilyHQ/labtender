"""Interpret Bambu job outcomes separately from independent device health reports."""

import re
import time

from hms_catalog import catalog
from telemetry import integer

# BambuStudio DeviceManager.cpp get_stage_string, resources/hms/hms_zh-cn_*.json.
# The 093 and 31B tables reverse these two meanings. Only stg_cur disambiguates.
REQUESTED = {0x03008001, 0x03008013}
CANCEL = 0x0300400C
REQUEST_STAGES = {5: "gcode", 16: "manual", 30: "gcode"}
FAULT_STAGES = {
    6: "耗材已用尽",
    17: "工具头前盖脱落",
    20: "喷嘴温控异常",
    21: "热床温控异常",
    23: "检测到电机丢步",
    26: "AMS 离线",
    27: "热端散热风扇转速过低",
    28: "腔体温控异常",
    32: "喷嘴可能裹料",
    33: "切刀异常",
    34: "首层检测异常",
    35: "喷嘴可能堵塞",
}
PRINT_MESSAGES = {
    0x03004000: "Z 轴归位失败",
    0x03004001: "工具头降温超时",
    0x03004002: "热床调平失败",
    0x03004005: "热端散热风扇转速异常",
    0x03004006: "喷嘴堵塞",
    0x03004008: "AMS 换料失败",
    0x03004009: "XY 轴归位失败",
    0x0300400A: "振动校准失败",
    0x0300400B: "打印机内部通信异常",
    0x0300400D: "断电续打失败",
    0x0300400E: "电机自检失败",
    0x03008000: "暂停原因未知，请查看打印机提示",
    0x03008007: "断电前的任务尚未完成",
    0x03008008: "喷嘴温控异常",
    0x03008009: "热床温控异常",
    0x0300800B: "切刀卡住",
    0x0300800C: "检测到电机丢步",
    0x0300800D: "耗材未正常挤出",
    0x0300800E: "打印文件不可用",
    0x0300800F: "机门已打开",
    0x03008010: "热端散热风扇转速异常",
    0x03008014: "喷嘴可能裹料或打印板位置异常",
    0x03008016: "挤出机无法出料",
    0x03008017: "热床上可能有异物",
    0x03008018: "腔体温控异常",
    0x03008019: "未检测到打印板",
    0x0300801A: "耗材挤出异常",
    0x0300801C: "挤出阻力异常，可能堵头",
    0x0300801D: "挤出电机位置传感器异常",
    0x0300801E: "挤出电机过载",
    0x07FF8011: "外置料盘耗材已用尽",
    **{0x07008011 + (i << 16): "AMS 耗材已用尽" for i in range(8)},
    **{0x18008011 + (i << 16): "AMS HT 耗材已用尽" for i in range(8)},
}
HMS_FALLBACK = {
    "03001000-00020001": "X 轴共振频率偏低，同步带可能松动",
    "03001100-00020001": "Y 轴共振频率偏低，同步带可能松动",
    "03000900-00020001": "挤出电机过载，可能堵头或卡料",
    "03000900-00020002": "挤出阻力异常，可能堵头或卡料",
    "03000900-00020003": "挤出机出料异常，可能堵头或打滑",
    "07000100-00020002": "AMS A 助力电机过载",
    "07004000-00020004": "AMS A 缓冲器位置信号异常",
}
FAILED = "打印失败，请检查打印机"
HMS_MESSAGE = re.compile(r"(?:.* · )?HMS ([0-9A-Fa-f]{8}-[0-9A-Fa-f]{8})")


def number_code(value):
    """MQTT integer, decimal string, or explicitly hexadecimal/padded device code."""
    if value is None or value == "":
        return 0
    if type(value) is int and 0 <= value <= 0xFFFFFFFF:
        return value
    if isinstance(value, str):
        if re.fullmatch(r"0[xX][0-9A-Fa-f]{1,8}|0[0-9A-Fa-f]{7}", value):
            return int(value, 16)
        if re.fullmatch(r"[0-9]{1,10}", value) and int(value) <= 0xFFFFFFFF:
            return int(value)
    return None


def merge_diagnostics(previous, patch, merged, changed_job, cancel_until):
    """Drop stale notices on resume, but keep the outcome of a dismissed cancel."""
    before, now = previous.get("gcode_state"), merged.get("gcode_state")
    old_code = number_code(previous.get("print_error"))
    if changed_job or (before == "PAUSE" and now != "PAUSE"):
        stage = integer(previous.get("stg_cur"))
        if "stg_cur" not in patch and (stage in REQUEST_STAGES or stage in FAULT_STAGES):
            merged.pop("stg_cur", None)
        if "print_error" not in patch and (changed_job or old_code in REQUESTED):
            merged.pop("print_error", None)
    # Firmware can send and dismiss a cancellation *before* sending FAILED.
    # Only bridge a short gap in the same active task, never a new run.
    code = number_code(merged.get("print_error"))
    clock = time.monotonic()
    if changed_job:
        cancel_until = 0
    elif now in ("FAILED", "IDLE") and before != "IDLE":
        if code == 0 and (old_code == CANCEL or clock < cancel_until):
            merged["print_error"] = CANCEL
        elif now == "FAILED" and before in ("CANCELLED", "CANCELED") and code == 0:
            merged["gcode_state"] = "CANCELLED"
        elif (before == now == "FAILED" and old_code and old_code not in REQUESTED
              and old_code != CANCEL and code in (0, CANCEL)):
            # A separate notice must not replace a specific terminal fault.
            merged["print_error"] = old_code
    elif before != now and old_code == CANCEL and "print_error" not in patch:
        merged.pop("print_error", None)
    if now in ("RUNNING", "PAUSE", "PREPARE", "SLICING"):
        if number_code(patch.get("print_error")) == CANCEL:
            return clock + 5
        if before == now and code in (0, CANCEL):
            return cancel_until
    return 0


def hms_message(pair, prefix="", original=None):
    table = catalog(prefix)
    if table is None and original and not original.startswith("HMS "):
        return original
    label = HMS_FALLBACK.get(pair) if table is None else table.get(pair.replace("-", ""))
    if not label and original:
        return original
    return f"{label} · HMS {pair}" if label else f"HMS {pair}"


def interpret(state, stage, code, alerts):
    errors = []
    result = {"state": state, "errors": errors}
    if state in ("CANCELLED", "CANCELED") or (state == "FAILED" and code == CANCEL):
        result["state"] = "CANCELLED"
    if code is None:
        errors.append("打印机上报的状态码无法识别")
    elif code in REQUESTED or code == CANCEL:
        # The printer may keep reporting a notice briefly after the state changes.
        if (state == "PAUSE" and code in REQUESTED) or (
            result["state"] == "CANCELLED" and code == CANCEL
        ):
            result["statusCode"] = f"0x{code:08X}"
    elif code:
        errors.append(f"{PRINT_MESSAGES.get(code, '打印错误')} · 0x{code:08X}")

    if state == "PAUSE":
        if stage in FAULT_STAGES:
            if not errors:
                errors.append(FAULT_STAGES[stage])
        elif not errors:
            if stage in REQUEST_STAGES:
                result["pauseReason"] = REQUEST_STAGES[stage]
            elif code in REQUESTED:
                result["pauseReason"] = "requested"
    if result["state"] == "FAILED" and code not in PRINT_MESSAGES:
        errors.insert(0, FAILED)
    errors.extend(alerts)
    return result


def diagnose(data, prefix=""):
    alerts = []
    reports = data.get("hms") or []
    if not isinstance(reports, list):
        reports = [None]
    for item in reports:
        if not isinstance(item, dict):
            alerts.append("设备健康提示无法识别")
            continue
        attr = number_code(item.get("attr"))
        code = number_code(item.get("code"))
        if attr is None or code is None or not (attr or code):
            alerts.append("设备健康提示无法识别")
        else:
            alerts.append(hms_message(f"{attr:08X}-{code:08X}", prefix))
    return interpret(
        data.get("gcode_state", "UNKNOWN"),
        integer(data.get("stg_cur")),
        number_code(data.get("print_error")),
        alerts,
    )


def is_calibration(task):
    # Exact built-in filenames only. A similarly named sliced model is still a print.
    return isinstance(task, str) and bool(re.fullmatch(
        r"(?:auto_cali_for_user(?:_param)?|auto_filament_cali|calibrate_motion_precision)\.gcode",
        task.rsplit("/", 1)[-1], re.I
    ))


def decode_history(row, prefix=""):
    """Interpret old messages for display, without changing saved rows or files."""
    if is_calibration(row.get("task")):
        row["calibration"] = True
    other = []
    code = None
    for message in row["errors"]:
        match = re.fullmatch(r"打印错误 0x([0-9a-fA-F]{8})", message)
        if match:
            code = int(match[1], 16)
        elif hms := HMS_MESSAGE.fullmatch(message):
            other.append(hms_message(hms[1].upper(), prefix, message))
        else:
            other.append(message)
    if code is not None:
        other = [msg for msg in other if msg != FAILED]
        row.update(interpret(row["state"], None, code, other))
    else:
        row["errors"] = other
