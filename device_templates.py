"""Device profiles are trusted code. Templates and their exports are data only."""

import hashlib
import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Profile:
    model: str
    name: str
    driver: str
    kind: str
    protocol: str
    help: str
    panels: tuple[str, ...] = ()
    stream: str | None = None
    files: str | None = None
    features: frozenset[str] = field(default_factory=frozenset)

    def describe(self, key, inputs):
        return dict(
            id=key,
            name=self.name,
            model=self.model,
            kind=self.kind,
            protocol=self.protocol,
            help=self.help,
            inputs=inputs,
            panels=self.panels,
            driver=self.driver,
        )


# Hardware capabilities cannot be granted by an imported file.
PRINT_PANELS = ("camera", "temperature", "materials")
PROFILES = {
    "bambu-a1": Profile(
        "A1",
        "Bambu Lab A1",
        "bambu",
        "3d",
        "Bambu LAN · MQTT",
        "JPEG 现场画面、打印任务与切片、AMS Lite 槽位。设备不支持余量读取。",
        PRINT_PANELS,
        "mjpeg",
        "ftps",
        frozenset({"openFrame", "amsLite"}),
    ),
    "bambu-x2d": Profile(
        "X2D",
        "Bambu Lab X2D",
        "bambu",
        "3d",
        "Bambu LAN · MQTT",
        "H.264 现场画面、打印任务与切片、双喷嘴和 AMS。仅记录可识别料卷的余量。",
        PRINT_PANELS,
        "fmp4",
        "internal",
        frozenset(
            {
                "dual",
                "chamber",
                "auxFans",
                "amsEnvironment",
                "remaining",
                "manualExternal",
            }
        ),
    ),
    "princiao-smart-2-pro": Profile(
        "Smart 2 Pro",
        "Princiao Smart 2 Pro",
        "princiao-ipp",
        "photo",
        "IPP",
        "核对 Smart 2 Pro 身份，读取打印状态、任务和色带余量。",
        ("queue", "media"),
    ),
    "makera-cnc": Profile(
        "Makera CNC",
        "Makera CNC",
        "makera-udp",
        "cnc",
        "UDP 3333",
        "仅监听设备的状态广播，不连接控制端口。",
    ),
    "http-json": Profile(
        "HTTP JSON",
        "通用 HTTP JSON",
        "http-json",
        "generic",
        "HTTP GET · JSON",
        "从局域网的只读状态接口提取指定字段。地址、端口和路径在添加设备时填写。",
    ),
}
BUILTINS = {
    key: dict(schemaVersion=1, name=p.name, profile=key, panels=list(p.panels))
    for key, p in PROFILES.items()
    if p.kind != "generic"
}
LEGACY = {PROFILES[key].model: key for key in BUILTINS}
CUSTOM_ID = re.compile(r"custom-[0-9a-f]{32}")
MAX_TEMPLATES = 100


def profile_for_model(model):
    return PROFILES[LEGACY[model]]


def supports(model, feature):
    return model in LEGACY and feature in profile_for_model(model).features


class TemplateError(ValueError):
    pass


def text(value, label, maximum, *, optional=False):
    if not isinstance(value, str):
        raise TemplateError(f"请检查{label}")
    value = value.strip()
    if (not value and not optional) or len(value) > maximum or not value.isprintable():
        raise TemplateError(f"{label}须为不超过 {maximum} 个可显示字符")
    return value


def check_keys(data, allowed):
    if not isinstance(data, dict) or data.keys() - allowed:
        raise TemplateError("模板含有不支持的字段。请勿包含设备地址、凭据或脚本")


def normalize(raw):
    """Whitelist every export field, even for locally stored definitions."""
    if (
        not isinstance(raw, dict)
        or type(raw.get("schemaVersion")) is not int
        or raw["schemaVersion"] != 1
    ):
        raise TemplateError("不支持的模板版本，请选择 Labtender v1 模板")
    key = raw.get("profile")
    if not isinstance(key, str) or key not in PROFILES:
        raise TemplateError("本节点不支持模板指定的连接方式")
    profile = PROFILES[key]
    result = dict(
        schemaVersion=1, name=text(raw.get("name"), "模板名称", 48), profile=key
    )
    if profile.kind != "generic":
        check_keys(raw, result.keys() | {"panels"})
        panels = raw.get("panels", list(profile.panels))
        if (
            not isinstance(panels, list)
            or any(p not in profile.panels for p in panels)
            or len(panels) != len(set(panels))
        ):
            raise TemplateError("模板包含该设备不支持的详情面板")
        return result | dict(panels=[p for p in profile.panels if p in panels])

    check_keys(raw, result.keys() | {"category", "interval", "metrics"})
    category = text(raw.get("category"), "设备分类", 14)
    if category.casefold() in {"3d 打印机", "照片打印机", "cnc"}:
        raise TemplateError("请使用与内置分类不同的分类名")
    interval = raw.get("interval")
    if type(interval) is not int or not 5 <= interval <= 3600:
        raise TemplateError("读取间隔须为 5 至 3600 的整数秒")
    fields = raw.get("metrics")
    if not isinstance(fields, list) or not 1 <= len(fields) <= 12:
        raise TemplateError("请配置 1 至 12 个显示字段")
    metrics = []
    labels, paths = set(), set()
    for i, item in enumerate(fields, 1):
        check_keys(item, {"label", "path", "unit"})
        label = text(item.get("label"), f"第 {i} 项名称", 20)
        path = text(item.get("path"), f"第 {i} 项字段路径", 128)
        unit = text(item.get("unit", ""), f"第 {i} 项单位", 12, optional=True)
        if not re.fullmatch(r"[\w-]+(?:\.[\w-]+){0,9}", path):
            raise TemplateError(f"第 {i} 项路径无效，请用点分隔字段名或数组下标")
        if any(
            re.search(
                r"password|passwd|secret|token|api_?key|credential|authorization|__proto__|constructor|prototype",
                part,
                re.IGNORECASE,
            )
            for part in path.split(".")
        ):
            raise TemplateError(f"第 {i} 项路径包含保留或敏感字段")
        if label.casefold() in labels or path in paths:
            raise TemplateError("显示名称和字段路径都不能重复")
        labels.add(label.casefold())
        paths.add(path)
        metrics.append(dict(label=label, path=path, unit=unit))
    return result | dict(category=category, interval=interval, metrics=metrics)


def catalog(config):
    result = dict(BUILTINS)
    custom = config.get("templates", {})
    if not isinstance(custom, dict):
        return result
    for key, value in custom.items():
        if CUSTOM_ID.fullmatch(key):
            try:
                result[key] = normalize(value)
            except TemplateError:
                # A damaged local template cannot switch its devices to a different
                # protocol or keep unrelated devices from starting.
                continue
    return result


def prepare(config):
    """Resolve pre-template devices in memory. Never rewrite config on startup."""
    templates = catalog(config)
    for row in config.get("devices", []):
        row.setdefault("enabled", True)
        if "templateId" not in row:
            model = row.get("model") or row["name"].split()[-1]
            row["templateId"] = LEGACY.get(model)
        key = row["templateId"]
        if not isinstance(key, str):
            row["templateId"] = None
            continue
        definition = templates.get(key)
        if definition:
            model = PROFILES[definition["profile"]].model
            if row.get("model", model) != model:
                # Never send an existing device's credentials to an unrelated driver.
                row["templateId"] = None
            else:
                row["model"] = model
    return templates


def public_info(key, definition):
    """Only display metadata goes into the dashboard and the event stream."""
    p = PROFILES[definition["profile"]]
    view = dict(
        templateId=key,
        templateName=definition["name"],
        kind=p.kind,
        model=p.model,
        panels=definition.get("panels", []),
    )
    if p.kind == "3d":
        view.update(
            cameraStream=p.stream,
            openFrame="openFrame" in p.features,
            remainingSupported="remaining" in p.features,
            manualExternal="manualExternal" in p.features,
        )
    if p.kind == "generic":
        label = definition["category"]
        slug = hashlib.sha256(label.casefold().encode()).hexdigest()[:16]
        view.update(
            categoryId="group-" + slug,
            categoryLabel=label,
            interval=definition["interval"],
        )
    return view
