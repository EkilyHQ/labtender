"""Shared device management for one collector process."""

import asyncio
import ipaddress
import json
import os
import re
import tempfile
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles

import nodes
from branding import DEFAULT, changed
from cnc import CNC, CNC_MODEL
from photo import adapter, Photo, MODEL


def persist(path, config):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = Path(temp.name)
        try:
            temp.write(json.dumps(config, indent=2, ensure_ascii=False).encode())
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def validate(data, existing, network):
    row = dict(existing or {})
    for key in ("name", "host", "serial", "code", "model", "certificate_sha256"):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError
        if value and value.strip():
            row[key] = value.strip()
    ip = ipaddress.IPv4Address(row["host"])
    lan = ipaddress.IPv4Network(network)
    if (
        ip not in lan
        or ip in (lan.broadcast_address, lan.network_address)
        or ip.is_loopback
    ):
        raise HTTPException(400, "请输入实验室网段内的设备地址")
    if existing and existing["model"] != row.get("model"):
        raise ValueError
    if row.get("model") in (MODEL, CNC_MODEL):
        if not 1 <= len(row["name"]) <= 64:
            raise ValueError
        for k in ("serial", "code", "certificate_sha256"):
            row.pop(k, None)
        row.setdefault("id", uuid.uuid4().hex)
        row.setdefault("enabled", True)
        return row
    if not (
        1 <= len(row["name"]) <= 64
        and row["model"] in {"A1", "X2D"}
        and re.fullmatch("[A-Za-z0-9]{8,32}", row["serial"])
        and re.fullmatch("[!-~]{8}", row["code"])
    ):
        raise HTTPException(400, "请检查名称、型号、序列号和 8 位访问码")
    if row.get("certificate_sha256") and not re.fullmatch(
        "[a-f0-9]{64}", row["certificate_sha256"]
    ):
        raise HTTPException(400, "证书指纹应为 64 位小写十六进制")
    if existing and any(row[k] != existing.get(k) for k in ("serial", "model")):
        raise HTTPException(400, "更换实体设备请新增记录")
    row.setdefault("id", uuid.uuid4().hex)
    row.setdefault("enabled", True)
    return row


async def inspect_device(p, camera):
    for _ in range(60):
        if p.snapshot()["online"]:
            break
        await asyncio.sleep(0.2)
    telemetry = p.snapshot()["online"]
    if isinstance(p, CNC):
        return dict(broadcast=telemetry)
    if isinstance(p, Photo):
        return dict(identity=telemetry, ipp=telemetry)
    if camera and telemetry:
        try:
            await p.camera.get()
        except OSError:
            pass
    return dict(
        identity=p.client.verified,
        mqtt=p.connected,
        telemetry=telemetry,
        camera=p.camera.available if camera and telemetry else None,
    )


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
):
    admin = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    lock = asyncio.Lock()
    version = uuid.uuid4().hex
    for row in config["devices"]:
        row.setdefault("model", row["name"].split()[-1])
        row.setdefault("enabled", True)

    @admin.middleware("http")
    async def authorized(req: Request, call_next):
        host = req.headers.get("host")
        if tuple(req.scope["server"]) == ("127.0.0.1", port):
            if req.client.host != "127.0.0.1" or host not in (
                f"localhost:{port}",
                f"127.0.0.1:{port}",
            ):
                return Response(status_code=403)
        elif not dashboard_access or not dashboard_access(req):
            return Response(status_code=403)
        if req.method != "GET" and (
            req.headers.get("origin") != "http://" + host
            or req.headers.get("x-labtender") != "manage"
            or req.headers.get("content-type") != "application/json"
        ):
            return Response(status_code=403)
        res = await call_next(req)
        res.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        res.headers["Cache-Control"] = "no-store"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'"
        )
        return res

    @admin.get("/mark.svg")
    def mark():
        return FileResponse("dist/mark.svg")

    @admin.get("/manage/nodes")
    async def node_records():
        if directory is None:
            raise HTTPException(503)
        return directory(private=True)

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

    @admin.get("/manage/devices")
    async def records():
        live = {p.info["id"]: p.snapshot() for p in printers}
        rows = []
        for d in config["devices"]:
            state = live.get(d["id"], {})
            item = {
                k: d[k]
                for k in ("id", "name", "model", "host", "serial", "enabled")
                if k in d
            }
            item.update(
                online=state.get("online", False),
                camera=state.get("camera"),
                pinned=bool(d.get("certificate_sha256")),
            )
            rows.append(item)
        return dict(devices=rows, version=version, demo=demo)

    @admin.post("/manage/{action}")
    async def change(action: str, req: Request):
        nonlocal version
        if action not in {"save", "test", "enable", "disable", "remove"}:
            raise HTTPException(404)
        if lock.locked():
            raise HTTPException(409, "正在处理另一项操作，请稍后重试")
        async with lock:
            try:
                data = await req.json()
                if not isinstance(data, dict):
                    raise ValueError
                if "nodeId" in data and data["nodeId"] != (identity or {}).get(
                    "nodeId"
                ):
                    raise HTTPException(403)
                if data.get("version") != version:
                    raise HTTPException(409, "配置已变更，请重新加载")
                rows = config["devices"]
                old = next((d for d in rows if d["id"] == data.get("id")), None)
                if not old and (data.get("id") or action not in ("save", "test")):
                    raise HTTPException(404, "设备不存在")
                if action in ("save", "test"):
                    row = validate(data, old, config["lan"])
                    if any(
                        d is not old
                        and (
                            ("serial" in row and d.get("serial") == row["serial"])
                            or d["host"] == row["host"]
                        )
                        for d in rows
                    ):
                        raise HTTPException(409, "设备序列号或地址已存在")
                else:
                    row = old | dict(enabled=action == "enable")
            except (ValueError, KeyError, TypeError):
                raise HTTPException(400, "设备信息不完整或格式有误") from None
            previous = next((p for p in printers if p.info["id"] == row["id"]), None)
            changed = not old or any(
                old.get(k) != row.get(k) for k in ("host", "code", "certificate_sha256")
            )
            candidate = None
            try:
                if action in ("test", "enable") or (action == "save" and changed):
                    if demo:
                        ok = row.get("code") != "00000000"
                        report = (
                            dict(broadcast=True)
                            if row["model"] == CNC_MODEL
                            else (
                                dict(identity=True, ipp=True)
                                if row["model"] == MODEL
                                else dict(
                                    identity=True, mqtt=ok, telemetry=ok, camera=ok
                                )
                            )
                        )
                    else:
                        candidate = adapter(row, home / "printer.cer")
                        candidate.start()
                        report = await inspect_device(candidate, action == "test")
                    if action == "test":
                        if (
                            previous
                            and not changed
                            and report.get("camera") is not None
                        ):
                            previous.camera.available = report["camera"]
                        return report
                    if not report.get(
                        "telemetry", report.get("ipp", report.get("broadcast"))
                    ):
                        return JSONResponse(
                            {
                                "detail": "未收到有效遥测，原配置已保留",
                                "checks": report,
                            },
                            status_code=422,
                        )
                updated = [
                    row if d is old else d
                    for d in rows
                    if d is not old or action != "remove"
                ]
                if not old:
                    updated.append(row)
                if not demo:
                    persist(home / "config.json", config | dict(devices=updated))
                config["devices"] = updated
                version = uuid.uuid4().hex
                if previous and (candidate or not row["enabled"]):
                    printers.remove(previous)
                    asyncio.create_task(asyncio.to_thread(previous.stop))
                elif previous:
                    previous.info["name"] = row["name"]
                if candidate and row["enabled"]:
                    printers.append(candidate)
                    candidate = None
                printers.sort(
                    key=lambda p: next(
                        i for i, d in enumerate(updated) if d["id"] == p.info["id"]
                    )
                )
                return {"ok": True}
            except OSError:
                raise HTTPException(503, "配置或连接不可用，未能完成操作") from None
            finally:
                if candidate:
                    await asyncio.to_thread(candidate.stop)

    @admin.get("/")
    def index():
        return FileResponse("dist/manage.html")

    admin.mount("/assets", StaticFiles(directory="dist/assets", check_dir=False))
    return admin
