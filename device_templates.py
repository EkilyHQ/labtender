"""One data format and validation path for shipped and locally authored templates."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from protocols import BINDINGS, PROTOCOLS

CUSTOM_ID = re.compile(r"custom-[0-9a-f]{32}")
MAX_TEMPLATES = 100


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


BUILTINS = {}
LEGACY = {}
SENSITIVE = re.compile(
    r"password|passwd|secret|token|api_?key|credential|authorization|__proto__|constructor|prototype|serial|access_?code|certificate",
    re.I,
)


def upgrade_v1(raw):
    key = raw.get("profile")
    if key == "http-json":
        check_keys(
            raw, {"schemaVersion", "name", "profile", "category", "interval", "metrics"}
        )
        return {k: v for k, v in raw.items() if k != "profile"} | dict(
            schemaVersion=2, driver=key
        )
    if not isinstance(key, str) or key not in BUILTINS:
        raise TemplateError("本节点不支持模板指定的连接方式")
    check_keys(raw, {"schemaVersion", "name", "profile", "panels"})
    original = BUILTINS[key]
    return original | dict(
        name=raw.get("name"), panels=raw.get("panels", original["panels"])
    )


def parse_options(raw, protocol):
    fields = protocol.fields
    check_keys(raw, {f["key"] for f in fields})
    values = {}
    for field in fields:
        key, label = field["key"], field["label"]
        value = raw.get(key)
        if field["type"] == "select":
            if not any(
                type(c["value"]) is type(value) and c["value"] == value
                for c in field["choices"]
            ):
                raise TemplateError(f"请检查{label}")
        elif field["type"] == "number":
            if type(value) is not int or not field["min"] <= value <= field["max"]:
                raise TemplateError(
                    f"{label}须为 {field['min']} 到 {field['max']} 的整数"
                )
        else:
            value = text(value, label, 48)
        values[key] = value
    for f in fields:
        if condition := f.get("when"):
            if (
                values[condition[0]] != condition[1]
                and values[f["key"]] != f["default"]
            ):
                raise TemplateError(f"{f['label']}需要支持读数的 AMS")
    return values


def parse_bindings(raw):
    check_keys(raw, set(BINDINGS))
    result = {}
    for key, (label, _) in BINDINGS.items():
        name = text(raw.get(key), label, 64)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name) or SENSITIVE.search(
            name
        ):
            raise TemplateError(f"请检查{label}的数值字段名")
        if name in result.values():
            raise TemplateError("数值字段名不能重复")
        result[key] = name
    return result


def validate_options(spec):
    driver = spec["driver"]
    opts = spec["options"]
    if driver == "udp-status":
        indexes = [value for key, value in opts.items() if key.endswith("Column")]
        if len(set(indexes)) != len(indexes) or max(indexes) > opts["columns"]:
            raise TemplateError("列号不能重复或超过广播列数")
    if driver == "ipp" and any(";" in s for s in (spec["model"], opts["manufacturer"])):
        raise TemplateError("厂商和型号不能包含分号")
    if driver == "bambu":
        if opts["camera"] == "none" and "camera" in spec["panels"]:
            raise TemplateError("显示现场画面前请选择相机数据源")
        if opts["camera"] == "tls-jpeg" and opts["files"] == "internal":
            raise TemplateError("相机和切片读取不能共用 6000 端口")
        # Known hardware is a ceiling, never a source of implicit capabilities.
        for base in BUILTINS.values():
            if base["driver"] != driver or spec["model"].casefold() not in {
                base["model"].casefold(),
                base["name"].casefold(),
            }:
                continue
            actual = base["options"]
            for f in PROTOCOLS[driver].fields:
                k = f["key"]
                if opts[k] != actual[k] and opts[k] not in (False, "none", "manual"):
                    raise TemplateError(
                        f"{base['name']} 不支持所选的{f['label']}，请核对硬件配置"
                    )


# Discovery never supplies a URL, credentials, executable code or a port to probe.
DISCOVERY_METHODS = {
    "bambu": "bambu",
    "ipp": "ipp",
    "udp-status": "udp-status",
    "http-json": "mdns",
}


def discovery_rule(raw, driver):
    method = DISCOVERY_METHODS[driver]
    if not isinstance(raw, dict) or raw.get("method") != method:
        raise TemplateError("发现方式与连接协议不匹配")
    if method in ("bambu", "ipp"):
        check_keys(raw, {"method", "models"})
        values = raw.get("models")
        if not isinstance(values, list) or not 1 <= len(values) <= 12:
            raise TemplateError("请填写 1 至 12 个广播型号")
        models = [text(v, "广播型号", 96) for v in values]
        if len(set(m.casefold() for m in models)) != len(models) or any(
            any(c in m for c in ",，*/\\:") for m in models
        ):
            raise TemplateError("请填写不重复的完整广播型号，不支持通配符或地址")
        return dict(method=method, models=models)
    keys = {"method", "namePrefix"}
    if method == "mdns":
        keys.add("service")
    check_keys(raw, keys)
    prefix = text(raw.get("namePrefix", ""), "名称前缀", 48, optional=True)
    if any(c in prefix for c in "*/\\:"):
        raise TemplateError("名称前缀不支持通配符或地址")
    rule = dict(method=method, namePrefix=prefix)
    if method == "mdns":
        service = text(raw.get("service"), "mDNS 服务", 22).lower()
        if (
            not re.fullmatch(r"_[a-z0-9](?:[a-z0-9-]{0,13}[a-z0-9])?\._tcp", service)
            or "--" in service
            or not re.search("[a-z]", service.split(".")[0])
        ):
            raise TemplateError("请填写 mDNS 服务类型，例如 _http._tcp")
        if service == "_ipp._tcp":
            raise TemplateError("IPP 服务请使用 IPP 打印机模板")
        if not prefix and service == "_http._tcp":
            raise TemplateError("通用 HTTP 服务还需指定设备名称前缀")
        rule["service"] = service
    return rule


def normalize(raw):
    if (
        not isinstance(raw, dict)
        or type(raw.get("schemaVersion")) is not int
        or raw["schemaVersion"] not in (1, 2)
    ):
        raise TemplateError("不支持的模板版本，请选择 Labtender v1 或 v2 模板")
    if raw["schemaVersion"] == 1:
        raw = upgrade_v1(raw)
    key = raw.get("driver")
    if not isinstance(key, str) or key not in PROTOCOLS:
        raise TemplateError("本节点不支持模板指定的连接方式")
    protocol = PROTOCOLS[key]
    result = dict(
        schemaVersion=2, name=text(raw.get("name"), "模板名称", 48), driver=key
    )
    if "discovery" in raw:
        result["discovery"] = discovery_rule(raw["discovery"], key)
    if protocol.kind != "generic":
        allowed = set(result) | {"model", "panels", "options"}
        if key == "bambu":
            allowed.add("bindings")
        check_keys(raw, allowed)
        result["model"] = text(raw.get("model"), "设备型号", 48)
        result["options"] = parse_options(raw.get("options"), protocol)
        if key == "bambu":
            result["bindings"] = parse_bindings(raw.get("bindings"))
        panels = raw.get("panels")
        if (
            not isinstance(panels, list)
            or any(p not in protocol.panels for p in panels)
            or len(panels) != len(set(panels))
        ):
            raise TemplateError("模板包含该设备不支持的详情面板")
        result["panels"] = [p for p in protocol.panels if p in panels]
        validate_options(result)
        return result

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


# IDs on disk are stable references for existing installations. All hardware
# choices, including the camera and file reader, come from the JSON itself.
for builtin_key in ("bambu-a1", "bambu-x2d", "princiao-smart-2-pro", "makera-cnc"):
    source = Path(__file__).parent / "templates" / (builtin_key + ".json")
    definition = normalize(json.loads(source.read_text(encoding="utf-8")))
    BUILTINS[builtin_key] = definition
    LEGACY[definition["model"]] = builtin_key


@dataclass(frozen=True)
class Profile:
    model: str
    driver: str
    kind: str
    features: frozenset[str] = frozenset()
    stream: str | None = None
    files: str | None = None
    bindings: tuple[tuple[str, str], ...] = ()


def compile_template(spec):
    driver = spec["driver"]
    kind = PROTOCOLS[driver].kind
    if driver != "bambu":
        return Profile(spec.get("model", "HTTP JSON"), driver, kind)
    o = spec["options"]
    features = dict(
        openFrame=o["frame"] == "open",
        dual=o["tools"] == "dual",
        chamber=o["chamber"],
        auxFans=o["auxFans"],
        noFeeder=o["feeder"] == "none",
        amsLite=o["feeder"] == "ams-lite",
        remaining=o["remaining"],
        amsEnvironment=o["amsEnvironment"],
        manualExternal=o["external"] == "manual",
    )
    return Profile(
        spec["model"],
        driver,
        kind,
        frozenset(k for k, v in features.items() if v),
        {"tls-jpeg": "mjpeg", "rtsps": "fmp4", "none": None}[o["camera"]],
        None if o["files"] == "none" else o["files"],
        tuple(
            (default, spec["bindings"][key])
            for key, (_, default) in BINDINGS.items()
            if spec["bindings"][key] != default
        ),
    )


def identity(spec):
    """Connection credentials and history cannot move to another device family."""
    return (
        spec["driver"],
        spec.get("model"),
        spec.get("options", {}).get("manufacturer"),
    )


def same_reader(a, b):
    # Display changes can be applied in-place without interrupting a live printer.
    return identity(a) == identity(b) and all(
        a.get(k) == b.get(k) for k in ("bindings", "options")
    )


LEGACY_PROFILES = {m: compile_template(BUILTINS[k]) for m, k in LEGACY.items()}


def runtime(device):
    return getattr(device, "profile", None) or LEGACY_PROFILES[device.model]


def supports(model, feature):
    # Strings are only needed for pre-template historical observations and fixtures.
    p = model if isinstance(model, Profile) else LEGACY_PROFILES.get(model)
    return bool(p and feature in p.features)


def catalog(config):
    from template_catalog import active, retained

    result = active(config) | retained(config)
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
            model = compile_template(definition).model
            if row.get("model", model) != model:
                # Never send an existing device's credentials to an unrelated driver.
                row["templateId"] = None
            else:
                row["model"] = model
    return templates


def public_info(key, definition):
    """Only display metadata goes into the dashboard and the event stream."""
    p = compile_template(definition)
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
