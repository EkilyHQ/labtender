"""Declarative options shared by the editor and the node's protocol validators.

Code that performs I/O always lives on the node. No template gets to choose
a socket, credentials, command, URL, subscription or executable.
"""

from dataclasses import dataclass


def choice(key, label, default, *choices, when=None):
    return dict(
        key=key,
        label=label,
        default=default,
        type="select",
        choices=[dict(value=k, label=v) for k, v in choices],
        when=when,
    )


def toggle(key, label, off, on, default=False, *, when=None):
    return choice(key, label, default, (False, off), (True, on), when=when)


def integer(key, label, default, low, high):
    return dict(key=key, label=label, default=default, type="number", min=low, max=high)


def section(label, *fields):
    return dict(label=label, fields=fields)


# Logical destination, label and the default key inside a Bambu "print" message.
# Only numeric readings may be remapped. Status, identity, safety reports and
# file names always go through the protocol parser.
BINDINGS = {
    "progress": ("进度 · %", "mc_percent"),
    "minutes": ("剩余分钟", "mc_remaining_time"),
    "layer": ("当前层", "layer_num"),
    "layers": ("总层数", "total_layer_num"),
    "speedMode": ("速度档位", "spd_lvl"),
    "speed": ("速度倍率 · %", "spd_mag"),
    "nozzle": ("喷嘴温度", "nozzle_temper"),
    "nozzleTarget": ("喷嘴目标温度", "nozzle_target_temper"),
    "bed": ("热床温度", "bed_temper"),
    "bedTarget": ("热床目标温度", "bed_target_temper"),
    "partFan": ("模型冷却档位", "cooling_fan_speed"),
    "hotendFan": ("热端散热档位", "heatbreak_fan_speed"),
}


@dataclass(frozen=True)
class Protocol:
    driver: str
    name: str
    kind: str
    protocol: str
    help: str
    panels: tuple = ()
    sections: tuple = ()
    rules: tuple = ()

    @property
    def fields(self):
        return tuple(f for s in self.sections for f in s["fields"])

    def describe(self, inputs):
        bindings = (
            [
                dict(key=k, label=label, default=src)
                for k, (label, src) in BINDINGS.items()
            ]
            if self.driver == "bambu"
            else []
        )
        return dict(
            id=self.driver,
            name=self.name,
            kind=self.kind,
            protocol=self.protocol,
            help=self.help,
            panels=self.panels,
            inputs=inputs,
            sections=self.sections,
            rules=self.rules,
            bindings=bindings,
        )


PROTOCOLS = {
    "bambu": Protocol(
        "bambu",
        "Bambu LAN",
        "3d",
        "MQTT · TLS 8883",
        "读取 3D 打印机上报，记录任务与耗材。相机和切片按下方配置连接。",
        ("camera", "temperature", "materials"),
        (
            section(
                "现场画面与切片",
                choice(
                    "camera",
                    "相机数据源",
                    "none",
                    ("none", "不接入"),
                    ("tls-jpeg", "TLS JPEG · 6000 → MJPEG"),
                    ("rtsps", "RTSPS · 322 → H.264"),
                ),
                choice(
                    "files",
                    "切片读取与归档",
                    "none",
                    ("none", "不读取切片"),
                    ("ftps", "FTPS · 990"),
                    ("internal", "机内存储 · TLS 6000"),
                ),
            ),
            section(
                "机身与温控",
                choice(
                    "frame", "机身", "open", ("open", "开放式"), ("enclosed", "封闭式")
                ),
                choice(
                    "tools", "喷嘴", "single", ("single", "单喷嘴"), ("dual", "双喷嘴")
                ),
                toggle("chamber", "腔体温度", "不读取", "读取"),
                toggle("auxFans", "风扇", "模型与热端", "另含辅助与排风"),
            ),
            section(
                "供料与耗材",
                choice(
                    "feeder",
                    "供料系统",
                    "none",
                    ("none", "仅外置"),
                    ("ams-lite", "AMS Lite"),
                    ("ams", "AMS"),
                ),
                choice(
                    "external",
                    "外置料架",
                    "manual",
                    ("manual", "手动配置 · 不入库"),
                    ("tracked", "按识别信息入库"),
                ),
                toggle(
                    "remaining",
                    "料卷余量",
                    "不采信",
                    "仅采信已识别料卷",
                    when=["feeder", "ams"],
                ),
                toggle(
                    "amsEnvironment",
                    "AMS 温湿度",
                    "不读取",
                    "温度与原始湿度",
                    when=["feeder", "ams"],
                ),
            ),
        ),
        (
            ("设备身份", "校验打印机证书与序列号，可固定证书指纹"),
            ("状态来源", "device/{serial}/report → print"),
            ("任务与异常", "gcode_state、subtask_name、gcode_file、print_error、hms"),
            ("槽位与外置", "ams、vir_slot、vt_tray"),
            ("相机与信号", "ipcam、lights_report、wifi_signal"),
            ("记录方式", "自动合并任务与历史。启用切片读取后归档原文件。"),
        ),
    ),
    "ipp": Protocol(
        "ipp",
        "IPP",
        "photo",
        "IPP · 631 /ipp/print",
        "按厂商和型号核对照片打印机身份，读取状态、纸张和分辨率。",
        ("queue", "media"),
        (
            section(
                "身份与采集",
                dict(key="manufacturer", label="厂商（MFG）", default="", type="text"),
                integer("interval", "读取间隔（秒）", 15, 5, 3600),
                toggle("jobs", "打印任务", "不查询新任务", "当前任务与历史", True),
                toggle("ribbon", "色带余量", "不记录", "读取并记入耗材库", True),
            ),
        ),
        (
            ("设备身份", "printer-device-id 中的 MFG 与 MDL"),
            ("打印状态", "Get-Printer-Attributes → printer-state、queued-job-count"),
            ("相纸与分辨率", "media-ready、printer-resolution-default"),
            ("任务来源", "Get-Jobs → job-name、document-format、job-state"),
            ("色带来源", "marker-types 为 ink-ribbon 时读取 marker-levels"),
        ),
    ),
    "udp-status": Protocol(
        "udp-status",
        "UDP 广播",
        "cnc",
        "UDP · 3333",
        "被动接收 CNC 的 UTF-8 逗号分隔广播。列号从 1 开始，不连接广播中的端口。",
        (),
        (
            section(
                "广播格式",
                integer("columns", "每条广播的列数", 5, 4, 16),
                integer("timeout", "离线判定（秒）", 10, 3, 300),
                integer("nameColumn", "设备名称列", 1, 1, 16),
                integer("addressColumn", "设备地址列", 2, 1, 16),
                integer("portColumn", "端口列", 3, 1, 16),
                integer("statusColumn", "运行状态列", 5, 1, 16),
            ),
        ),
        (
            ("来源校验", "配置地址、广播来源与地址列须一致"),
            ("记录方式", "仅显示状态、在线情况和最近上报时间。忽略未使用的列。"),
        ),
    ),
    "http-json": Protocol(
        "http-json",
        "HTTP JSON",
        "generic",
        "HTTP GET · JSON",
        "从局域网的只读状态接口提取指定字段。地址、端口和路径在添加设备时填写。",
        rules=(
            ("读取方式", "仅限本地网段的只读 GET 请求，超时 5 秒，最多 64 KiB"),
            ("显示方式", "总览显示前三项，详情显示全部。缺失读数留空。"),
        ),
    ),
}
