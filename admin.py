"""Shared device management for one collector process."""

import asyncio
import ipaddress
import json
import os
import re
import sqlite3
import ssl
import tempfile
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import bed_check
import bed_ai
import file_folders
import storage_info
import studio_dataset
import shared_files
import shared_devices
from device_support import configured, retired_template
import host_plugins
import filament_analysis
import compute
import nodes
import mesh
import reprint
import template_catalog
import windows_host
from lan_discovery import Nearby
import supply_records
from materials import PriceBook
from branding import DEFAULT, changed, Sync
from device_adapters import DRIVERS, adapter, bind
from device_templates import (
    CUSTOM_ID,
    catalog,
    LEGACY,
    MAX_TEMPLATES,
    TemplateError,
    compile_template,
    prepare,
    same_reader,
)
from device_templates import (
    identity as reader_identity,
)
from device_templates import (
    normalize as normalize_template,
)
from json_device import check_endpoint, extract
from protocols import PROTOCOLS
from printers import Printer
from recovery import AddressRecovery, learned


def persist(path, config):
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(temp.name)
    try:
        with temp:
            temp.write(json.dumps(config, indent=2, ensure_ascii=False).encode())
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def validate(data, existing, network, templates):
    row = dict(existing or {})
    key = data.get("templateId", row.get("templateId") or LEGACY.get(data.get("model")))
    spec = templates.get(key)
    if not spec:
        raise HTTPException(400, "设备模板不存在，请重新选择")
    if existing and reader_identity(
        templates[existing["templateId"]]
    ) != reader_identity(spec):
        raise HTTPException(400, "请使用相同连接配置的模板。更换实体设备请新增记录")
    profile = compile_template(spec)
    if data.get("model", profile.model) != profile.model:
        raise HTTPException(400, "设备型号与模板不匹配")
    row.update(templateId=key, model=profile.model)
    inputs = DRIVERS[profile.driver].inputs
    for field in ("name", *inputs):
        value = data.get(field)
        if field == "port":
            if value is not None:
                row[field] = value
        elif value is not None:
            if not isinstance(value, str):
                raise ValueError
            if value.strip() or field not in {"code", "certificate_sha256"}:
                row[field] = value.strip()
    for field in ("serial", "code", "certificate_sha256", "port", "path"):
        if field not in inputs:
            row.pop(field, None)
    ip = ipaddress.IPv4Address(row["host"])
    lan = ipaddress.IPv4Network(network)
    if (
        ip not in lan
        or ip in (lan.broadcast_address, lan.network_address)
        or ip.is_loopback
    ):
        raise HTTPException(400, "请输入实验室网段内的设备地址")
    if not 1 <= len(row["name"]) <= 64 or not row["name"].isprintable():
        raise HTTPException(400, "请输入 1 至 64 个字符的设备名称")
    if profile.driver == "bambu":
        if not (
            re.fullmatch("[A-Za-z0-9]{8,32}", row["serial"])
            and re.fullmatch("[!-~]{8}", row["code"])
        ):
            raise HTTPException(400, "请检查序列号和 8 位访问码")
        if row.get("certificate_sha256") and not re.fullmatch(
            "[a-f0-9]{64}", row["certificate_sha256"]
        ):
            raise HTTPException(400, "证书指纹应为 64 位小写十六进制")
        if "saveBedPhotos" in data:
            if type(data["saveBedPhotos"]) is not bool:
                raise HTTPException(400, "清床照片设置有误")
            if data["saveBedPhotos"]:
                if data.get("bedPhotoPolicy") != bed_check.POLICY:
                    raise HTTPException(409, "清床照片共享规则已更新，请刷新页面并重新开启")
                if not bed_check.epoch(row):
                    row["bed_photo_opt_in"] = uuid.uuid4().hex
                    row["bed_photo_policy"] = bed_check.POLICY
            else:
                row.pop("bed_photo_opt_in", None)
                row.pop("bed_photo_policy", None)
        if existing and row["serial"] != existing["serial"]:
            raise HTTPException(400, "更换实体设备请新增记录")
    elif profile.driver == "http-json":
        try:
            check_endpoint(row, network)
        except ValueError:
            raise HTTPException(
                400,
                "请检查局域网设备地址、端口和只读路径。不可使用节点自身地址、查询参数或完整 URL",
            ) from None
    row.setdefault("id", uuid.uuid4().hex)
    row.setdefault("enabled", True)
    return row


async def read_template_body(req):
    body = bytearray()
    async for chunk in req.stream():
        if len(body) + len(chunk) > 128 * 1024:
            raise HTTPException(413, "模板或示例数据过大")
        body.extend(chunk)
    data = json.loads(body)
    if not isinstance(data, dict) or data.keys() - {
        "version",
        "nodeId",
        "id",
        "definition",
        "sample",
    }:
        raise TemplateError("模板请求格式有误")
    return data


def management(
    config,
    printers,
    home,
    port,
    demo=False,
    *,
    dashboard_access=None,
    identity=None,
    directory=None,
    history=None,
    room=None,
):
    admin = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    if room is not None:
        room.install(admin)
        room.plugins = admin.state.plugins = host_plugins.Plugins(home, room, persist, demo=demo)
        room.plugins.install(admin)
    lock = asyncio.Lock()
    book = PriceBook(config, None if demo else home, lock, persist)
    if room is not None and not demo:
        room.prices = book
        room.branding = Sync(config, home, lock, persist)
    version = edit_version = uuid.uuid4().hex
    templates = prepare(config)
    retired = set(template_catalog.retained(config))

    def active_templates():
        return {k: v for k, v in templates.items() if k not in retired}

    def update_catalog(changes):
        nonlocal version, retired
        if not demo:
            path = home / "config.json"
            if path.exists():
                saved = json.loads(path.read_bytes())
                prepare(saved)
                if saved != config:
                    raise OSError("Configuration modified outside the management service")
            persist(path, config | changes)
        config.update(changes)
        if "retainedTemplates" in changes:
            templates.clear()
            templates.update(catalog(config))
            retired = set(template_catalog.retained(config))
            # A source update only changes future choices. No running adapter is rebound.
        version = uuid.uuid4().hex

    updates = admin.state.template_updates = template_catalog.Updates(
        config, lock, update_catalog, room
    )

    def save_discovered(rows, moved):
        nonlocal version
        if not demo:
            path = home / "config.json"
            if path.exists():
                saved = json.loads(path.read_bytes())
                prepare(saved)
                if saved != config:
                    raise OSError("Configuration modified outside the management service")
            persist(path, config | dict(devices=rows))
        config["devices"] = rows
        # An address move invalidates stale writes. Polling clients can safely
        # rebase their form if manual configuration edits have not intervened.
        if moved:
            version = uuid.uuid4().hex

    recovery = admin.state.recovery = AddressRecovery(
        config, templates, printers, home, lock, save_discovered
    )

    @admin.middleware("http")
    async def authorized(req: Request, call_next):
        if mesh.TUNNEL in req.scope:
            if not req.scope[mesh.TUNNEL]() or not (mesh.agent_operation if req.scope.get("labtender.mcp") else mesh.permitted)(req.method, req.url.path):
                return Response(status_code=403)
            if match := mesh.HOST_ROUTE.fullmatch(req.url.path):
                if (not req.scope.get("labtender.operator") or not room or match[1] != room.identity["nodeId"]
                        or not mesh.host_operation(req.method, req.url.path)):
                    return Response(status_code=403)
                path = "/manage/" + match[2]
                req.scope.update(path=path, raw_path=path.encode())
            return await call_next(req)
        if (not req.client or len(req.headers.getlist("host")) != 1
                or len(req.headers.getlist("origin")) > 1
                or any(k == "forwarded" or k.startswith("x-forwarded-") or k == "x-real-ip"
                       for k in req.headers)):
            return Response(status_code=403)
        host = req.headers.get("host")
        if tuple(req.scope["server"]) == ("127.0.0.1", port):
            if req.client.host != "127.0.0.1" or host not in (
                f"localhost:{port}",
                f"127.0.0.1:{port}",
            ):
                return Response(status_code=403)
        elif not dashboard_access or not dashboard_access(req):
            return Response(status_code=403)
        if req.client.host != "127.0.0.1" and "labtender.tail.valid" in req.scope:
            req.scope["labtender.remote"] = True
            req.scope["labtender.operator"] = "tail:" + req.scope["labtender.tail"]
        if req.method != "GET" and (
            req.headers.get("origin") != "http://" + host
            or req.headers.get("x-labtender") != "manage"
            or req.headers.get("content-type") != (
                "application/octet-stream" if req.url.path in ("/manage/files/projects", "/manage/files/upload") or (
                    (req.url.path.startswith(compute.PREFIX + "/") and not req.url.path.endswith("/cancel")
                     or re.fullmatch(r"/manage/studio/drafts/[a-f0-9]{32}", req.url.path))
                    and req.query_params.get("format") != "mesh") or mesh.is_upload(re.sub(
                    r"^/manage/mesh/peer/[a-f0-9]{32}", "", req.url.path)) else "application/json"
            )
        ):
            return Response(status_code=403)
        res = await call_next(req)
        if req.scope.get("labtender.reconnect"):
            res.headers["Connection"] = "close"
        res.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        res.headers["Cache-Control"] = "no-store"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'"
        )
        return res

    @admin.get("/mark.svg")
    def mark():
        return FileResponse("dist/mark.svg")

    @admin.get("/manage/files/storage")
    async def storage(req: Request):
        if demo or not history or not home or req.scope.get("labtender.mcp"):
            raise HTTPException(403)
        uploads = getattr(admin.state, "job_uploads", None)
        staged = uploads.staged_files() if uploads else []
        return await asyncio.to_thread(storage_info.report, home, history, staged, room, photos)

    @admin.post("/manage/files/folders")
    async def organize_files(req: Request):
        if demo or history is None:
            raise HTTPException(403, "当前看板不支持整理文件")
        data = await mesh.settings_body(req, limit=40 * 1024)
        try:
            if room and (center := getattr(room, "center", None)) and center.ready():
                from studio_plans import Conflict
                center.local(req)
                try:
                    return await center.catalog.organize(data)
                except Conflict as exc:
                    raise HTTPException(409, str(exc)) from None
            return await asyncio.to_thread(file_folders.change, history, data, references=True)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(503, "暂时无法核对任务引用，请稍后重试") from None
        except sqlite3.Error:
            raise HTTPException(503, "暂时无法保存文件夹，请稍后重试") from None

    @admin.get("/manage/nodes")
    async def node_records():
        if directory is None:
            raise HTTPException(503)
        result = directory(private=True)
        if room is None:
            return result
        local = {"sharing": room.topology(), "plugins": room.plugins.catalog()}
        if room.replication:
            local["sync"] = room.replication.local()
        return [row | local if row.get("local") else row for row in result]

    @admin.post("/manage/node")
    async def edit_node(req: Request):
        if not identity:
            raise HTTPException(503)
        async with lock:
            try:
                data = await req.json()
                if not isinstance(data, dict):
                    raise ValueError
                if data.get("nodeId") != identity["nodeId"]:
                    raise HTTPException(403, "仅可修改本地节点")
                if set(data) != {"nodeId", "revision", "name", "locationName"}:
                    raise ValueError
                if data["revision"] != identity["revision"]:
                    raise HTTPException(409, "名称已在其他窗口修改，请取消编辑后重试")
                new = nodes.rename(identity, data)
                if not demo:
                    persist(home / "node.json", new)
                identity.update(new)
                return {"ok": True}
            except (ValueError, TypeError):
                raise HTTPException(
                    400, "地点和节点名称须为 1 至 40 个可显示字符"
                ) from None
            except OSError:
                raise HTTPException(503, "保存失败，原名称已保留") from None

    @admin.get("/manage/material-prices")
    async def prices(req: Request, spool: str = ""):
        if mesh.CALLER in req.scope:
            return book.legacy_rows()
        if spool:
            return book.price(spool)
        return config.get("materialPrices", {})

    @admin.get("/manage/material-purchases")
    async def material_purchases(req: Request):
        if mesh.CALLER not in req.scope:
            raise HTTPException(404)
        return book.rows

    @admin.post("/manage/material-prices")
    async def edit_price(req: Request):
        body = bytearray()
        async for chunk in req.stream():
            if len(body) + len(chunk) > 1024:
                raise HTTPException(413)
            body.extend(chunk)
        try:
            data = json.loads(body)
            spool = data["id"]
            if not isinstance(spool, str) or not re.fullmatch(r"[a-f0-9]{24}", spool):
                raise ValueError
            purchase = None
            if "rollPrice" in data or "netGrams" in data:
                total, grams = data["rollPrice"], data["netGrams"]
                amount = book.purchase_rate(total, grams)
                purchase = [total, grams]
            else:
                amount = data["amount"]
                if amount is not None and not book.valid(amount):
                    raise ValueError
        except (ValueError, KeyError, AttributeError, TypeError):
            raise HTTPException(422) from None
        async with lock:
            try:
                book.edit(spool, amount, data.get("revision", ""), purchase)
            except OSError:
                raise HTTPException(503, "单价未保存") from None
            return book.price(spool)

    @admin.get("/manage/branding")
    def branding():
        return config.get("branding", DEFAULT)

    @admin.post("/manage/branding")
    async def save_branding(req: Request):
        if lock.locked():
            raise HTTPException(409, "正在处理另一项操作，请稍后重试")
        async with lock:
            try:
                if int(req.headers.get("content-length", "0")) > 96000:
                    raise HTTPException(413, "图片数据过大")
                data = await req.json()
                if (
                    isinstance(data, dict)
                    and "nodeId" in data
                    and data["nodeId"] != (identity or {}).get("nodeId")
                ):
                    raise HTTPException(403)
                old = branding()
                if not isinstance(data, dict) or not isinstance(data.get("name"), str):
                    raise ValueError
                if data.get("revision") != old["revision"]:
                    raise HTTPException(409, "外观已在其他页面更改，请重新加载")
                new = changed(old, data)
                if not demo:
                    persist(home / "config.json", config | {"branding": new})
                config["branding"] = new
                return new
            except (KeyError, ValueError, TypeError):
                raise HTTPException(400, "请检查图片和看板名称") from None
            except OSError:
                raise HTTPException(503, "保存失败，原外观已保留") from None

    def list_templates():
        names = {k: v["name"] for k, v in template_catalog.subscriptions(config).items()}
        latest = {k.split("@")[0]: k for k in active_templates()}
        used = {d.get("templateId") for d in configured(config)}
        for key, spec in templates.items():
            if key in retired and key not in used:
                continue
            sid = key.split(":")[0]
            yield dict(
                id=key,
                builtin=not CUSTOM_ID.fullmatch(key),
                retired=key in retired,
                source=names.get(sid),
                replacement=latest.get(key.split("@")[0]) if key in retired else None,
                definition=spec,
            )

    @admin.get("/manage/devices")
    async def records():
        live = {p.info["id"]: p.snapshot() for p in printers}
        rows = []
        for d in configured(config):
            state = live.get(d["id"], {})
            item = {
                k: d[k]
                for k in (
                    "id",
                    "name",
                    "model",
                    "templateId",
                    "host",
                    "serial",
                    "enabled",
                    "port",
                    "path",
                )
                if k in d
            }
            item.update(
                online=state.get("online", False),
                camera=state.get("camera"),
                pinned=bool(d.get("certificate_sha256")),
                address=recovery.describe(d, state.get("online", False)),
            )
            if d.get("serial"):
                item["saveBedPhotos"] = bool(bed_check.epoch(d))
                if d.get("bed_photo_opt_in") and not item["saveBedPhotos"]:
                    item["legacyBedPhotos"] = True
            center = getattr(room, "center", None)
            if center and center.ready() and (desc := center.state.devices.get(shared_devices.fingerprint(d))):
                item["studioRevision"] = desc["revision"]
            rows.append(item)
        return dict(
            devices=rows,
            studioDiscovery=bool(discovery and discovery.current()),
            version=version,
            editVersion=edit_version,
            demo=demo,
            windows=bool(config.get("local_only")),
            profiles=[p.describe(DRIVERS[p.driver].inputs) for p in PROTOCOLS.values()],
            templateUpdates=updates.status(),
            templates=list(list_templates()),
            studioTemplates=(room.center.catalog.templates(templates) if room and
                             getattr(room, "center", None) and room.center.ready() else []),
        )

    @admin.get(mesh.TEMPLATES)
    async def shared_templates(req: Request):
        # A LAN browser cannot read a private library by guessing the route.
        if mesh.TUNNEL not in req.scope or not req.scope[mesh.TUNNEL]() or demo:
            raise HTTPException(403)
        shared = config.get("publishedTemplates")
        if not shared:
            raise HTTPException(404)
        return template_catalog.validate(shared, studio=True)

    @admin.post("/manage/template-updates")
    async def template_updates(req: Request):
        data = await mesh.settings_body(req, limit=8192)
        expected = data.pop("version", None)
        if expected != version:
            raise HTTPException(409, "模板已更新，请重新加载")
        action = data.pop("action", None)
        if demo:
            raise HTTPException(400, "模拟模式不连接模板库")
        try:
            if action is None and set(data) == {"automatic"} and type(data["automatic"]) is bool:
                async with lock:
                    update_catalog({"autoTemplates": data["automatic"]})
            elif action is None and not data:
                await updates.check()
            elif action == "subscribe" and set(data) in ({"name", "url"}, {"name", "peer"}):
                await updates.subscribe(data)
            elif (
                action in ("check", "remove")
                and set(data) == {"id"}
                and isinstance(data["id"], str)
            ):
                if action == "check":
                    await updates.check(data["id"])
                else:
                    await updates.remove(data["id"])
            elif action == "publish" and set(data) == {"ids"}:
                async with lock:
                    if expected != version:
                        raise HTTPException(409, "模板已更新，请重新加载")
                    update_catalog(
                        {"publishedTemplates": template_catalog.publish(config, data["ids"])}
                    )
            else:
                raise HTTPException(400, "请检查更新设置")
        except TemplateError as exc:
            raise HTTPException(400, str(exc)) from None
        except (ValueError, TypeError, KeyError, RecursionError, httpx.HTTPError, OSError):
            raise HTTPException(503, "无法读取或保存模板库，请检查地址或配对状态") from None
        return updates.status()

    @admin.post("/manage/templates/{action}")
    async def template_action(action: str, req: Request):
        nonlocal version, edit_version
        if action not in {"preview", "save", "remove"}:
            raise HTTPException(404)
        if lock.locked():
            raise HTTPException(409, "正在处理另一项操作，请稍后重试")
        async with lock:
            try:
                data = await read_template_body(req)
                if data.get("version") != version:
                    raise HTTPException(409, "配置已变更，请重新加载")
                if "nodeId" in data and data["nodeId"] != (identity or {}).get(
                    "nodeId"
                ):
                    raise HTTPException(403, "仅可修改本地节点")
                key = data.get("id")
                spec = (
                    None
                    if action == "remove"
                    else normalize_template(data.get("definition"))
                )
                if action == "preview":
                    response = {"definition": spec}
                    if "sample" in data:
                        if spec["driver"] != "http-json" or not isinstance(
                            data["sample"], str
                        ):
                            raise TemplateError("请提供 JSON 示例")
                        response["metrics"] = extract(
                            json.loads(data["sample"]), spec["metrics"]
                        )
                    return response
                if key in templates and not CUSTOM_ID.fullmatch(key):
                    raise HTTPException(403, "内置模板只读，可复制为新模板")
                if key is not None and key not in templates:
                    raise HTTPException(404, "模板不存在")
                if not isinstance(config.get("templates", {}), dict):
                    raise HTTPException(409, "本地模板库格式有误，原文件已保留")
                custom = dict(config.get("templates", {}))
                bound = (
                    any(d["templateId"] == key for d in configured(config))
                    if key
                    else False
                )
                if action == "remove":
                    if not key:
                        raise TemplateError("请选择模板")
                    if bound:
                        raise HTTPException(409, "该模板仍有关联设备，包含已停用的设备")
                    del custom[key]
                else:
                    if key is None:
                        if sum(not retired_template(s) for s in custom.values()) >= MAX_TEMPLATES:
                            raise HTTPException(409, "已达到自定义模板数量上限")
                        key = "custom-" + uuid.uuid4().hex
                    if bound and not same_reader(spec, templates[key]):
                        raise HTTPException(
                            409,
                            "已关联设备的协议、型号与采集规则已锁定。请先复制，再单独测试连接",
                        )
                    if any(
                        value["name"].casefold() == spec["name"].casefold()
                        for other, value in templates.items()
                        if key != other
                    ):
                        raise HTTPException(409, "模板名称已存在，请换一个名称")
                    custom[key] = spec
                if not demo:
                    persist(home / "config.json", config | {"templates": custom})
                config["templates"] = custom
                if spec is None:
                    del templates[key]
                else:
                    templates[key] = spec
                    for device in printers:
                        if device.info.get("templateId") == key:
                            bind(device, key, spec)
                version = edit_version = uuid.uuid4().hex
                return {"ok": True, "id": key}
            except TemplateError as exc:
                raise HTTPException(400, str(exc)) from None
            except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
                raise HTTPException(400, "模板或示例 JSON 格式有误") from None
            except OSError:
                raise HTTPException(503, "无法保存，原模板已保留") from None

    photos = bed_check.Photos(None if demo else home, config)
    photos.room = room
    admin.state.photos = photos
    admin.state.bed_sampler = bed_check.Sampler(photos, printers, lock)
    reprint.register(admin, printers, history, lock, demo, photos)
    if not demo and room is not None and history is not None and home is not None:
        room.plugins.measurement_block = lambda: bed_ai.measurement_block(admin.state)
        room.plugins.analysis_blocked = lambda: bed_ai.analysis_blocked(admin.state)
        room.plugins.training_blocked = lambda: bed_ai.training_blocked(admin.state)
        room.plugins.control_busy = lambda: bed_ai.control_busy(admin.state)
        room.plugins.archive_busy = lambda: bed_ai.control_busy(admin.state, include_staged=False)
        room.plugins.analysis = filament_analysis.Coordinator(room.plugins, history)
        photos.ai = bed_ai.Service(room.plugins, photos, history)
        photos.ai.install(admin)
        admin.state.dataset = studio_dataset.Dataset(room, photos)
        admin.state.dataset.install(admin)
        room.shared = shared_devices.SharedDevices(room, config, admin.state.reprints)
        room.shared.install(admin)
        admin.state.reprints.shared = room.shared
        room.files = shared_files.Library(home, room, history, admin.state.reprints)
        admin.state.reprints.library_saved = room.files.saved
        room.files.install(admin)
        from studio_center import Center
        room.center = Center(room, home, config, printers, history, admin.state.reprints, lock, recovery)
        room.center.install(admin)
        import history_match
        room.plugins.matcher = history_match.Matcher(room.plugins, history)
        room.plugins.matcher.install(admin)
    if room is not None and history is not None and (demo or home is not None):
        room.weights = supply_records.WeightBook(config, None if demo else home, lock, persist)
        supply_records.install(admin, room, history, config, room.weights)

    async def control(req: Request, label: str, send, *, speed=False):
        try:
            data = await req.json()
        except ValueError:
            raise HTTPException(400, "请求格式有误") from None
        if not isinstance(data, dict) or not isinstance(data.get("id"), str):
            raise HTTPException(400, "请求格式有误")
        if speed:
            if (set(data) != {"id", "jobId", "level", "previous"}
                    or not isinstance(data["jobId"], str) or not data["jobId"]
                    or any(type(data[k]) is not int or not 1 <= data[k] <= 4 for k in ("level", "previous"))):
                raise HTTPException(400, "请选择有效的打印速度档位")
            args = (data["level"], data["jobId"], data["previous"])
        else:
            if set(data) != {"id", "on"} or type(data["on"]) is not bool:
                raise HTTPException(400, f"仅支持{label}开关")
            args = (data["on"],)
        if lock.locked():
            raise HTTPException(409, "设备配置正在变更")
        async with lock:
            printer = next((p for p in printers if isinstance(p, Printer)
                            and p.info["id"] == data["id"]), None)
            if demo or not printer:
                raise HTTPException(404, f"当前设备不支持{label}控制")
            try:
                if room and room.center and room.center.tasks.execution(data["id"]):
                    sent = await room.center.tasks.control(printer, req.url.path.split("/")[-1], args, send)
                else:
                    sent = send(printer, *args)
            except (ValueError, OSError, RuntimeError):
                sent = False
            if not sent:
                raise HTTPException(409, f"{label}状态已变化或暂不可用")
            return {"pending": True}

    @admin.post("/manage/light", status_code=202)
    async def chamber_light(req: Request):
        return await control(req, "机内灯", Printer.set_chamber_light)

    @admin.post("/manage/sound", status_code=202)
    async def prompt_sound(req: Request):
        return await control(req, "提示音", Printer.set_prompt_sound)

    @admin.post("/manage/speed", status_code=202)
    async def print_speed(req: Request):
        return await control(req, "打印速度", Printer.set_speed, speed=True)

    nearby = Nearby()
    discovery = None

    @admin.post("/manage/discover")
    async def discover_devices(req: Request):
        data = await mesh.settings_body(req)
        if data.keys() - {"refresh"} or type(data.get("refresh", False)) is not bool:
            raise HTTPException(400, "发现请求格式有误")
        if demo:
            return dict(devices=[], scanning=False, unavailable=[])
        if discovery and discovery.current():
            room.center.local(req)
            return await discovery.search(data.get("refresh", False))
        return await nearby.search(config, active_templates(), data.get("refresh", False))

    # Never capture endpoints installed by the update service or other host modules.
    @admin.post("/manage/save")
    @admin.post("/manage/test")
    @admin.post("/manage/enable")
    @admin.post("/manage/disable")
    @admin.post("/manage/remove")
    async def change(req: Request):
        action = req.url.path.rsplit("/", 1)[-1]
        data = await mesh.settings_body(req, limit=8192)
        if "discoveryToken" in data:
            if not discovery:
                raise HTTPException(409, "请重新查找设备")
            room.center.local(req)
            return await discovery.select(action, data)
        return await change_local(action, data)

    async def change_local(action, data, *, valid=None, confirm=None, expected=None):
        nonlocal version, edit_version
        if lock.locked():
            raise HTTPException(409, "正在处理另一项操作，请稍后重试")
        async with lock:
            if valid:
                valid()
            network, iface = config.get("lan"), config.get("interface")
            try:
                if "nodeId" in data and data["nodeId"] != (identity or {}).get(
                    "nodeId"
                ):
                    raise HTTPException(403)
                if data.get("version") != version:
                    raise HTTPException(409, "配置已变更，请重新加载")
                rows = configured(config)
                old = next((d for d in rows if d["id"] == data.get("id")), None)
                if not old and (data.get("id") or action not in ("save", "test")):
                    raise HTTPException(404, "设备不存在")
                previous = next((p for p in printers if old and p.info["id"] == old["id"]), None)
                if action in ("save", "test"):
                    if config.get("local_only"):
                        iface, network = windows_host.select_lan(data.get("host") or (old or {}).get("host"))
                        if any(d is not old for d in rows) and network != config["lan"]:
                            raise HTTPException(400, "请使用已配置的设备网段")
                    if data.get("templateId") in retired and (not old or old["templateId"] != data["templateId"]):
                        raise HTTPException(409, "该模板已有新版，请重新选择")
                    row = validate(data, old, network, templates)
                    if old and row["host"] != old["host"]:
                        row.pop("previous_host", None)
                    if any(
                        d is not old
                        and (
                            ("serial" in row and d.get("serial") == row["serial"])
                            or (
                                d["host"] == row["host"]
                                and (
                                    "path" not in d
                                    or "path" not in row
                                    or (d["port"], d["path"])
                                    == (row["port"], row["path"])
                                )
                            )
                        )
                        for d in rows
                    ):
                        raise HTTPException(409, "设备序列号或地址已存在")
                else:
                    row = old | dict(enabled=action == "enable")
            except (ValueError, KeyError, TypeError):
                raise HTTPException(400, "设备信息不完整或格式有误") from None
            row = learned(row, previous)
            changed = (
                not old
                or any(
                    old.get(k) != row.get(k)
                    for k in ("host", "code", "certificate_sha256", "path", "port")
                )
                or ("path" in row and row["templateId"] != old["templateId"])
                or (
                    old
                    and action in ("save", "test")
                    and not same_reader(
                        templates[row["templateId"]], templates[old["templateId"]]
                    )
                )
            )
            candidate = None
            try:
                if action in ("test", "enable") or (action == "save" and changed):
                    spec = templates.get(row.get("templateId"))
                    if not spec:
                        raise HTTPException(400, "设备模板不可用")
                    driver = DRIVERS[spec["driver"]]
                    if demo:
                        report = driver.simulate(row, spec)
                    else:
                        candidate = adapter(row, spec, home, network)
                        if not old and spec["driver"] == "bambu" and not row.get("certificate_sha256"):
                            try:
                                pin = await asyncio.to_thread(candidate.enrollment_pin)
                            except ssl.SSLCertVerificationError:
                                raise HTTPException(422, "证书验证失败，请核对打印机序列号和 IP 地址") from None
                            except OSError:
                                raise HTTPException(503, "无法建立安全连接，请检查打印机地址和局域网连接") from None
                            if pin:
                                return JSONResponse({
                                    "detail": "请核对打印机序列号",
                                    "certificateCandidate": pin,
                                }, status_code=409)
                        if valid:
                            valid()
                        candidate.start()
                        report = await driver.inspect(candidate, action == "test")
                        if valid:
                            valid()
                            if (expected and driver.required in report and report[driver.required]
                                    and (not report.get("identity") or
                                         shared_devices.fingerprint(learned(row, candidate)) != expected)):
                                raise HTTPException(409, "设备身份与发现结果不一致，请重新查找")
                    if action == "test":
                        if (
                            previous
                            and not changed
                            and report.get("camera") is not None
                        ):
                            previous.camera.available = report["camera"]
                        return report
                    if report.get(driver.required) is not True:
                        return JSONResponse(
                            {
                                "detail": "未收到有效遥测，原配置已保留",
                                "checks": report,
                            },
                            status_code=422,
                        )
                    row = learned(row, candidate)
                    if row.get("ipp_uuid") and any(
                        other is not old and other.get("ipp_uuid") == row["ipp_uuid"]
                        for other in rows
                    ):
                        raise HTTPException(409, "此打印机已在设备列表中")
                if confirm:
                    await confirm()
                # A human edit of a verified alternate binding can succeed
                # after the original publisher is gone. Periodic scans may
                # never usurp a profile with stale local settings.
                center = getattr(room, "center", None)
                if (old and action == "save" and row.get("enabled", True) and center and center.ready()
                        and (key := shared_devices.fingerprint(old)) and (desc := center.state.devices.get(key))
                        and desc["source"] != center.me
                        and any(old.get(k) != row.get(k) for k in
                                ("name", "templateId", "serial", "host", "code", "certificate_sha256"))):
                    error = "工作室档案或设备身份已变化。请刷新后核对。"
                    if (shared_devices.fingerprint(row) != key or not (candidate or previous)
                            or type(data.get("studioRevision")) is not int):
                        raise HTTPException(409, error)
                    try:
                        applied = await center.devices.publish(row, candidate or previous, templates[row["templateId"]],
                                                               expected_revision=data["studioRevision"])
                    except (ValueError, KeyError, OSError, TypeError):
                        raise HTTPException(409, error) from None
                    if not applied:
                        raise HTTPException(409, error)
                updated = [
                    row if d is old else d
                    for d in config["devices"]
                    if d is not old or action != "remove"
                ]
                if not old:
                    updated.append(row)
                if not demo:
                    if action == "remove" and old.get("serial"):
                        try:
                            await asyncio.to_thread(
                                photos.remove_device, old["id"], data.get("eraseBedPhotos") is True,
                                lambda: persist(home / "config.json", config | dict(devices=updated)),
                            )
                        except (OSError, sqlite3.Error):
                            raise HTTPException(503, "无法一并移除清床照片和设备配置") from None
                    else:
                        saved = config | dict(devices=updated)
                        if config.get("local_only"):
                            saved.update(lan=network, interface=iface)
                        persist(home / "config.json", saved)
                        if config.get("local_only"):
                            config.update(lan=network, interface=iface)
                            recovery.lan = ipaddress.ip_network(network)
                config["devices"] = updated
                version = edit_version = uuid.uuid4().hex
                if previous and (candidate or not row["enabled"]):
                    printers.remove(previous)
                    asyncio.create_task(asyncio.to_thread(previous.stop))
                elif previous:
                    previous.info["name"] = row["name"]
                    bind(previous, row["templateId"], templates[row["templateId"]])
                if candidate and row["enabled"]:
                    printers.append(candidate)
                    candidate = None
                order = {d["id"]: i for i, d in enumerate(configured(config))}
                printers.sort(key=lambda p: order.get(p.info["id"], len(order)))
                return {"ok": True, "id": row["id"]}
            except (OSError, ValueError):
                raise HTTPException(503, "配置或连接不可用，未能完成操作") from None
            finally:
                if candidate:
                    await asyncio.to_thread(candidate.stop)

    if not demo and room and room.center:
        from studio_discovery import Discovery
        discovery = room.center.discovery = Discovery(room.center, nearby, active_templates,
                                                       lambda: version, change_local)

    @admin.get("/")
    def index():
        return FileResponse("dist/manage.html")

    admin.mount("/assets", StaticFiles(directory="dist/assets", check_dir=False))
    return admin
