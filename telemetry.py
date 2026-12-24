"""Allowlisted, read-only printer readings. Never relay whole firmware objects."""

import re
import math
import time

from device_templates import supports


def fresh_sample(stamp, tick, limit, *, now=None):
    """Both local clocks must agree. Never infer receipt time from a snapshot."""
    if type(stamp) not in (int, float) or type(tick) not in (int, float):
        return False
    wall = time.time() if now is None else now
    return stamp > 0 and 0 <= wall - stamp < limit and 0 <= time.monotonic() - tick < limit


def fresh_telemetry(printer, *, state_limit=45, now=None):
    """A partial MQTT update cannot renew the last actual machine state."""
    wall = time.time() if now is None else now
    return (fresh_sample(printer.updated, getattr(printer, "updated_tick", None), 45, now=wall)
            and fresh_sample(printer.state_updated, getattr(printer, "state_tick", None),
                             state_limit, now=wall))


FIELDS = {
    "spd_lvl",
    "spd_mag",
    "nozzle_type",
    "nozzle_diameter",
    "wifi_signal",
    "cooling_fan_speed",
    "heatbreak_fan_speed",
    "big_fan1_speed",
    "big_fan2_speed",
    "stg_cur",
    "mc_print_sub_stage",
    "gcode_file_prepare_percent",
    "ams_status",
    "ipcam",
    "lights_report",
    "home_flag",
    "fun",
    "cfg",
    "support_prompt_sound",
    "upgrade_state",
    "care",
}
MODES = {1: "静音", 2: "标准", 3: "运动", 4: "狂暴"}
STAGES = {
    0: "打印中",
    1: "自动调平",
    2: "热床预热",
    3: "振动补偿",
    4: "换料",
    5: "G-code 暂停",
    6: "缺料暂停",
    7: "喷嘴加热",
    8: "动态流量校准",
    9: "扫描热床",
    10: "检查首层",
    11: "识别打印板",
    13: "工具头归位",
    14: "清洁喷嘴",
    15: "检查挤出机温度",
    16: "手动暂停",
    19: "流量校准",
    22: "退料",
    24: "进料",
    25: "电机降噪校准",
    29: "腔体降温",
    30: "G-code 暂停",
}
MATERIALS = {
    "hardened_steel": "硬化钢",
    "stainless_steel": "不锈钢",
    "HS01": "硬化钢",
    "HH01": "硬化钢",
    "brass": "黄铜",
    "tungsten_carbide": "碳化钨",
}


def numeric(v, low, high):
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and low <= n <= high else None


def integer(v, high=65535):
    n = numeric(v, 0, high)
    return int(n) if n is not None and n.is_integer() else None


def flags(v):
    if isinstance(v, int) and v >= 0:
        return v
    if isinstance(v, str) and re.fullmatch("[0-9a-fA-F]{1,16}", v):
        return int(v, 16)


def obj(x):
    return x if isinstance(x, dict) else {}


def objects(x):
    return [v for v in x if isinstance(v, dict)] if isinstance(x, list) else []


def prompt_sound(data):
    """Bambu Studio DevPrintOptionsParser: newer flags override home_flag."""
    home = data.get("home_flag")
    supported = enabled = None
    if type(home) is int and -(1 << 31) <= home < (1 << 32):
        supported = bool(home & (1 << 18))
        enabled = bool(home & (1 << 17))
    if "fun" in data:
        fun = flags(data["fun"]) if isinstance(data["fun"], str) else None
        supported = fun is not None and bool(fun & (1 << 8))
    if "cfg" in data:
        cfg = flags(data["cfg"]) if isinstance(data["cfg"], str) else None
        enabled = None if cfg is None else bool(cfg & (1 << 22))
    if "support_prompt_sound" in data:
        supported = data["support_prompt_sound"] is True
    return enabled if supported else None


def readings(data, model, temps):
    result = {}
    stage = data.get("gcode_state")
    active = stage in ("PREPARE", "SLICING", "RUNNING", "PAUSE")
    stage_id = integer(data.get("stg_cur"))
    if active:
        mode = MODES.get(integer(data.get("spd_lvl")))
        speed = numeric(data.get("spd_mag"), 1, 500)
        if mode or speed:
            result["speed"] = dict(mode=mode, percent=speed)
        if stage_id in STAGES and (stage_id or stage == "RUNNING") and (
            stage == "PAUSE" or stage_id not in (5, 6, 16, 30)
        ):
            result["phase"] = STAGES[stage_id]
        prep = integer(data.get("gcode_file_prepare_percent"), 100)
        if prep is not None and (stage in ("SLICING", "PREPARE") or prep < 100):
            result["filePreparation"] = prep

    signal = re.fullmatch(r"(-\d{1,3})\s*dBm", str(data.get("wifi_signal", "")), re.I)
    if signal and -120 <= int(signal[1]) < 0:
        result["wifiDbm"] = int(signal[1])
    fans = {"part": "cooling_fan_speed", "hotend": "heatbreak_fan_speed"}
    if supports(model, "auxFans"):
        fans.update(aux="big_fan1_speed", chamber="big_fan2_speed")
    result["fanLevels"] = {
        key: n
        for key, field in fans.items()
        if (n := integer(data.get(field), 15)) is not None
    }
    tools = (
        objects(obj(obj(data.get("device")).get("nozzle")).get("info"))
        if supports(model, "dual")
        else []
    )
    if not tools:
        tools = [
            dict(type=data.get("nozzle_type"), diameter=data.get("nozzle_diameter"))
        ]
    nozzles = []
    for tool in tools:
        index = integer(tool.get("id"), 1)
        material = MATERIALS.get(str(tool.get("type")))
        diameter = numeric(tool.get("diameter"), 0.1, 2)
        if material or diameter:
            target = (temps.get("tool" + str(index)) or [None, None])[1]
            nozzles.append(
                dict(
                    index=index,
                    material=material,
                    diameter=diameter,
                    heatingEnabled=target > 0 if target is not None else None,
                )
            )
    result["nozzles"] = nozzles

    external_only = supports(model, "noFeeder")
    ams = {} if external_only else obj(data.get("ams"))
    status = None if external_only else integer(data.get("ams_status"))
    operation = (
        {0: "空闲", 1: "换料中", 2: "识别 RFID", 3: "辅助模式", 4: "校准中"}.get(
            status >> 8
        )
        if status is not None
        else None
    )
    if operation:
        result["feeding"] = operation
    if active and (operation == "换料中" or stage_id in (4, 22, 24)):
        step = integer(data.get("mc_print_sub_stage"), 255)
        if step:
            result["changeStep"] = step
    reading = flags(ams.get("tray_reading_bits"))
    done = flags(ams.get("tray_read_done_bits"))
    present = flags(ams.get("tray_exist_bits"))
    if reading or operation == "识别 RFID":
        result["rfid"] = "读取中"
    elif reading == 0 and present and done is not None and done & present == present:
        result["rfid"] = "读取完成"
    environment = []
    if supports(model, "amsEnvironment"):
        for unit in objects(ams.get("ams")):
            index = integer(unit.get("id"), 255)
            t = numeric(unit.get("temp"), 0.1, 100)
            rh = numeric(unit.get("humidity_raw"), 1, 100)
            if index is not None and (t or rh):
                environment.append(dict(index=index, temperature=t, humidity=rh))
    result["amsEnvironment"] = environment

    lights = {}
    for item in objects(data.get("lights_report")):
        key = str(item.get("node"))
        if key in ("chamber_light", "work_light") and item.get("mode") in (
            "on",
            "off",
            "flashing",
        ):
            lights[key] = {"on": "开", "off": "关", "flashing": "闪烁"}[item["mode"]]
    result["lights"] = lights
    sound = prompt_sound(data)
    if sound is not None:
        result["promptSound"] = sound
    camera = obj(data.get("ipcam"))
    for field, name in [
        ("ipcam_record", "printerRecording"),
        ("timelapse", "timelapse"),
    ]:
        if camera.get(field) in ("enable", "disable"):
            result[name] = camera[field] == "enable"
    if camera.get("resolution") in ("480p", "720p", "1080p", "2k", "4k"):
        result["resolution"] = camera["resolution"]
    update = obj(data.get("upgrade_state"))
    state = {
        "IDLE": "空闲",
        "DOWNLOADING": "下载中",
        "UPGRADING": "升级中",
        "SUCCESS": "升级成功",
        "FAILED": "升级失败",
    }.get(str(update.get("status")))
    if state:
        result["firmwareUpdate"] = state
    if isinstance(data.get("hms"), list):
        result["healthAlerts"] = len(data["hms"])
    return result
