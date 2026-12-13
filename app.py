import asyncio
import atexit
import ipaddress
import json
import os
import signal
import sqlite3
import socket
import subprocess
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote

import psutil
from fastapi import Query, FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import nodes
from agent_mcp.gateway import Gateway
from admin import persist
import print_history
import reprint
from branding import DEFAULT
from hms_catalog import family
from materials import Inventory, record, ribbon_batch
from printers import mapped_report, normalize, Printer
from json_device import DEMO_DOCUMENT, extract
from device_adapters import adapter
from device_templates import (
    BUILTINS,
    LEGACY,
    prepare,
    public_info,
    runtime,
    compile_template,
)
from photo import MODEL
from cnc import CNC_MODEL

home = Path.home() / ".config/labtender"
demo = os.getenv("LABTENDER_DEMO") == "1"
demo_since = time.time()
history = print_history.History(":memory:" if demo else home / "print-history.sqlite3")
inventory = Inventory(None if demo else home / "materials.json")
config = {} if demo else json.loads((home / "config.json").read_text())


@atexit.register
def close_history():
    # One shared database across the dashboard and management listeners.
    if history.db is not None:
        history.db.close()


def load_devices(config, home):
    templates = prepare(config)
    devices = []
    for row in config.get("devices", []):
        if row["enabled"] and row["templateId"] in templates:
            spec = templates[row["templateId"]]
            devices.append(adapter(row, spec, home, config["lan"], config.get("interface")))
    return devices


printers = load_devices(config, home)
identity = {}
hardware = nodes.hardware(demo)
tail_state = "Running" if demo else None
local = {}
peers = set()
sample = {}
last_tick = 0


def own_peers(status):
    owner = status["Self"]["UserID"]
    if not owner or status["BackendState"] != "Running" or status["Self"].get("Tags"):
        return set()
    return {
        ip
        for peer in status["Peer"].values()
        if peer.get("UserID") == owner and not peer.get("Tags")
        for ip in peer["TailscaleIPs"]
    }


def network():
    addrs = {
        a.address: name
        for name, items in psutil.net_if_addrs().items()
        for a in items
        if a.family == socket.AF_INET
    }
    try:
        status = json.loads(
            subprocess.check_output(["tailscale", "status", "--json"], timeout=3)
        )
        return addrs, own_peers(status), status.get("BackendState")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return addrs, set(), None


def allowed(source, destination):
    ip = ipaddress.ip_address(source)
    if ip.is_loopback:
        return True
    interface = local.get(destination)
    if interface == "tailscale0":
        return source in peers
    if interface is None or interface != config.get("interface"):
        return False
    return ip in ipaddress.ip_network(config["lan"])


def can_manage(request: Request):
    """Dashboard editing is opt-in and never inherited from tailnet read access."""
    source = request.client.host
    dest, port = request.scope["server"]
    if config.get("lan_management") is not True or not allowed(source, dest):
        return False
    if ipaddress.ip_address(source).is_loopback:
        names = {"localhost", "127.0.0.1"}
    elif local.get(dest) == config.get("interface") and local.get(dest) != "tailscale0":
        names = {dest, *config.get("hosts", [])}
    else:
        return False
    host = request.headers.get("host", "").lower()
    return host in {f"{name.lower()}:{port}" for name in names}


def metrics():
    ram, disk = psutil.virtual_memory(), psutil.disk_usage("/")
    sensor = Path("/sys/class/thermal/thermal_zone0/temp")
    try:
        temp = round(int(sensor.read_text()) / 1000, 1)
    except (OSError, ValueError):
        temp = None
    return dict(
        cpu=psutil.cpu_percent(),
        temperature=temp,
        ram=ram.percent,
        memoryAvailableMB=round(ram.available / 2**20),
        memoryUsedMB=round((ram.total - ram.available) / 2**20),
        memoryMB=round(ram.total / 2**20),
        disk=disk.percent,
        diskFreeGB=round(disk.free / 2**30, 1),
        diskUsedGB=round(disk.used / 2**30, 1),
        diskGB=round(disk.total / 2**30, 1),
        uptime=int(time.time() - psutil.boot_time()),
    )


def fixtures():
    result = []
    reports = []
    for index, model in enumerate(("A1", "X2D")):
        patch = dict(
            gcode_state="RUNNING" if not index else "IDLE",
            spd_lvl=2,
            spd_mag=100,
            wifi_signal="-58dBm",
            stg_cur=0,
            nozzle_type="hardened_steel",
            nozzle_diameter="0.4",
            cooling_fan_speed=8,
            heatbreak_fan_speed=12,
            ams_status=768,
            lights_report=[dict(node="chamber_light", mode="on")],
            home_flag=0 if index else 1 << 18,
            ipcam=dict(ipcam_record="disable", timelapse="disable", resolution="1080p"),
            upgrade_state=dict(status="IDLE"),
            hms=[],
            nozzle_temper=218 if not index else 26,
            nozzle_target_temper=220 if not index else 0,
            bed_temper=60 if not index else 25,
            bed_target_temper=60 if not index else 0,
        )
        if not index:
            patch.update(
                mc_percent=68,
                subtask_name="Gridfinity · 模块收纳盒",
                layer_num=136,
                total_layer_num=200,
                mc_remaining_time=42,
            )
        else:
            patch.update(
                chamber_temper=28,
                big_fan1_speed="0",
                big_fan2_speed="0",
                device=dict(
                    nozzle=dict(
                        info=[dict(id=i, diameter=0.4, type="HS01") for i in (0, 1)]
                    )
                ),
            )
        colors = (
            ["FEAA43FF", "253848FF", "77C8AEFF", "F3EFE5FF"]
            if not index
            else ["ED715CFF", "9E90E7FF", "4682CEFF", None]
        )
        patch["ams"] = dict(
            tray_now="0" if not index else "255",
            tray_reading_bits="0",
            tray_read_done_bits="f",
            tray_exist_bits="f" if not index else "7",
            ams=[
                dict(
                    id="0",
                    temp="29.2" if index else "0.0",
                    humidity_raw="37" if index else None,
                    tray=[
                        dict(
                            id=str(i),
                            tray_color=color,
                            tray_type="PLA" if color else None,
                        )
                        for i, color in enumerate(colors)
                    ],
                )
            ],
        )
        reports.append(patch)
        result.append(
            dict(
                id=model.lower(),
                name="Bambu Lab " + model,
                model=model,
                kind="3d",
                online=True,
                connection="live",
                updated=time.time(),
                **normalize(patch, model),
            )
        )
    result.append(
        dict(
            id="photo",
            model=MODEL,
            name="Princiao Smart 2 Pro",
            kind="photo",
            online=True,
            updated=time.time(),
            state="IDLE",
            message="Ready",
            photoJobs=[],
            errors=[],
            queue=0,
            accepting=True,
            ribbon=80,
            media="na_index-4x6_4x6in",
            resolution="300dpi",
            connection="live",
        )
    )
    result.append(
        dict(
            id="cnc",
            model=CNC_MODEL,
            name="Makera CNC",
            kind="cnc",
            online=True,
            updated=time.time(),
            state="Idle",
            errors=[],
            connection="live",
        )
    )
    for device in result:
        key = LEGACY[device["model"]]
        device.update(public_info(key, BUILTINS[key]))
    # User-created devices in the sandbox exercise the same readers and display
    # metadata as the four fixed fixtures. No network activity or private files.
    for row in config.get("devices", []):
        key = row.get("templateId")
        spec = config.get("templates", {}).get(key) or BUILTINS.get(key)
        if not row.get("enabled") or not spec:
            continue
        view = public_info(key, spec)
        state = dict(errors=[], online=True, connection="live", updated=time.time())
        if view["kind"] == "generic":
            metrics = extract(DEMO_DOCUMENT, spec["metrics"])
            online = any(m["value"] is not None for m in metrics)
            state.update(
                metrics=metrics,
                online=online,
                connection="live" if online else "offline",
                updated=time.time() if online else None,
                state="ONLINE" if online else "UNKNOWN",
                errors=[] if online else ["未匹配到有效字段"],
            )
        elif view["kind"] == "3d":
            profile = compile_template(spec)
            packet = reports[int("dual" in profile.features)]
            state.update(normalize(mapped_report(packet, profile), profile))
            if state.get("task") and profile.files:
                state["jobId"] = "sample"
        elif view["kind"] == "photo":
            state.update(
                state="IDLE",
                photoJobs=[],
                queue=0,
                accepting=True,
                media="na_index-4x6_4x6in",
                ribbon=80 if spec["options"]["ribbon"] else None,
                resolution="300dpi",
            )
        else:
            state.update(state="Idle")
        result.append(view | state | dict(id=row["id"], name=row["name"]))
    return result


def read_materials(devices, sources=None):
    batches = []
    missing = []
    for pos, row in enumerate(devices):
        if row["kind"] == "photo":
            batches.append(ribbon_batch(row))
        elif row["kind"] == "3d":
            same_snapshot = True
            if demo:
                entries = []
                for i, item in enumerate(row["materials"]):
                    source = dict(
                        tray_uuid=(
                            f"ab{pos}{i:013}" if pos < 2 else row["id"][:28] + f"{i:04}"
                        ),
                        tray_sub_brands=(
                            "PLA Translucent" if pos and not i else "PLA Basic"
                        ),
                    )
                    level = [63, 39, 12, 0][i] if row["remainingSupported"] else None
                    entries.append(
                        record(
                            row["id"],
                            source,
                            item | dict(type="PLA", status="loaded", remaining=level),
                            row["updated"],
                        )
                    )
                slots = {entry["slot"]: entry["id"] for entry in entries}
                if pos == 0:
                    prior = entries[0] | dict(
                        deviceId="x2d",
                        slot="AMS 1 · 3",
                        remaining=49,
                        remainingAt=demo_since - 3600,
                        lastSeen=demo_since - 3600,
                    )
                    batches.append((devices[1], [prior], {}))
                if pos == 1:
                    older = entries[1] | dict(
                        id="old",
                        name="PETG HF",
                        type="PETG",
                        lastSeen=demo_since - 86400,
                        remainingAt=demo_since - 86400,
                        remaining=26,
                    )
                    entries.append(older)
            else:
                printer = sources[pos]
                with printer.lock:
                    entries, slots = printer.reports.drain(row["online"])
                    # A new report may have replaced the spool since snapshot().
                    same_snapshot = printer.updated == row["updated"]
            batches.append((row, entries, slots))
            if not same_snapshot:
                continue
            for item in row["materials"]:
                key = slots.get(item["label"])
                if key and item["status"] == "loaded" and item["remaining"] is None:
                    missing.append((row["id"], key, item))
    inventory.collect(batches)
    for device_id, key, item in missing:
        level = inventory.cached_remaining(device_id, key, item["label"])
        if level is not None:
            item["cachedRemaining"] = level


def bed_sampler(dashboard):
    admin = getattr(dashboard.state, "management", None)
    return getattr(admin.state, "bed_sampler", None) if admin is not None else None


async def collect():
    global local, peers, sample, last_tick, tail_state
    sampler = bed_sampler(app)
    next_check = 0
    while True:
        if not demo and time.monotonic() >= next_check:
            local, peers, tail_state = await asyncio.to_thread(network)
            next_check = time.monotonic() + 10
        sources = list(printers)
        devices = fixtures() if demo else [p.snapshot() for p in sources]
        read_materials(devices, sources)
        if demo:
            devices[0]["jobId"] = "sample"
        else:
            if sampler:
                for device, plan in list(sampler.plans.items()):
                    if plan.identity[0] not in sources:
                        del sampler.plans[device]
            for printer, row in zip(sources, devices):
                if sampler and isinstance(printer, Printer):
                    sampler.observe(printer, row)
                if isinstance(printer, Printer) and runtime(printer).files:
                    row["canReprint"] = reprint.capable(printer)
                    printer.job.observe(printer, row)
            events = print_history.collect(printers)
            if events or history.error:
                await asyncio.to_thread(history.record, events)
            if not history.error:
                for printer in printers:
                    if isinstance(printer, Printer) and runtime(printer).files:
                        printer.job.preserve(printer, history)
            queued = [d for d in devices if d.get("canReprint")]
            if queued:
                try:
                    plans = await asyncio.to_thread(history.print_queues, [d["id"] for d in queued])
                    for d in queued:
                        d["printQueue"] = plans.get(d["id"], dict(revision=0, items=[]))
                except (sqlite3.Error, ValueError):
                    for d in queued:
                        d["queueError"] = True
        if inventory.due():
            await asyncio.to_thread(inventory.flush)
        system = (
            dict(
                cpu=12,
                temperature=46.2,
                ram=36,
                memoryMB=905,
                memoryAvailableMB=579,
                memoryUsedMB=326,
                disk=42,
                diskGB=14.6,
                diskFreeGB=8.5,
                diskUsedGB=6.1,
                uptime=1075200,
            )
            if demo
            else metrics()
        )
        for device in devices:
            device.update(nodes.source(identity))
        sample = dict(
            brandingRevision=config.get("branding", DEFAULT)["revision"],
            system=system,
            devices=devices,
            demo=demo,
            timestamp=time.time(),
        )
        last_tick = time.monotonic()
        await asyncio.sleep(2)


async def warm_previews():
    while True:
        await asyncio.sleep(5)
        stats = sample.get("system", {})
        if (history.previews and not history.error and stats.get("cpu", 100) < 60
                and stats.get("memoryAvailableMB", 0) >= 128 and stats.get("diskFreeGB", 0) >= 0.6):
            await asyncio.to_thread(history.warm_next)


@asynccontextmanager
async def lifespan(app):
    identity.update(nodes.initialize(None if demo else home / "node.json", persist))
    if demo and history.db is None:
        for i, (device, task, state) in enumerate(
            [
                ("a1", "抽屉分隔板", "FINISH"),
                ("x2d", "线材架", "FINISH"),
                ("a1", "插槽测试件", "FAILED"),
                ("a1", "收纳盒底座", "FINISH"),
                ("a1", "Gridfinity · 模块收纳盒", "RUNNING"),
            ]
        ):
            first = demo_since - 3600 * (16 - 3 * i)
            event = dict(
                device=device,
                printer="Bambu Lab " + device.upper(),
                task=task,
                state="RUNNING",
                identity=None,
                first=first,
                seen=first,
                progress=0,
                layer=0,
                layers=200,
                errors=[],
            )
            history.record(
                [
                    event,
                    event
                    | dict(
                        first=first + 3600,
                        seen=first + 3600,
                        state=state,
                        progress=100 if state == "FINISH" else 68,
                        layer=200 if state == "FINISH" else 136,
                        errors=["打印失败，请检查打印机"] if state == "FAILED" else [],
                        slice=dict(plate=1, grams=38.2, filename=task + ".gcode.3mf"),
                    ),
                ]
            )
        history.record([dict(
            device="photo", printer="Princiao Smart 2 Pro", first=demo_since,
            photoJobs=[
                dict(identity=f"sample-{i}", task=task, format=fmt, state=state,
                     first=demo_since-3600*i, ended=demo_since-3600*i+68, open=False)
                for i, (task, fmt, state) in enumerate([
                    ("海岸日落.jpg", "image/jpeg", "FINISH"),
                    ("工作室合影", "image/urf", "CANCELLED"),
                    ("春日花园.jpg", "image/jpeg", "FINISH"),
                ], 1)
            ],
        )])
    for printer in printers:
        if isinstance(printer, Printer):
            # History can be unavailable without preventing live observation.
            with suppress(sqlite3.Error, ValueError, TypeError):
                printer.events.terminal = await asyncio.to_thread(
                    history.last_cancellation, printer.info["id"]
                )
        printer.start()
    task = asyncio.create_task(collect())
    warmer = None if demo else asyncio.create_task(warm_previews())
    recovery = None
    if not demo and hasattr(app.state, "recovery"):
        recovery = asyncio.create_task(app.state.recovery.run(lambda: local))

    def supervise(done):
        if not done.cancelled() and done.exception():
            # Fail closed and let systemd restart a failed collection loop.
            os.kill(os.getpid(), signal.SIGTERM)

    task.add_done_callback(supervise)
    try:
        while not sample:
            if task.done():
                task.result()
            await asyncio.sleep(0.05)
        async with mcp.run():
            yield
    finally:
        if warmer:
            warmer.cancel()
            with suppress(asyncio.CancelledError):
                await warmer
        if recovery:
            recovery.cancel()
            with suppress(asyncio.CancelledError):
                await recovery
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        sampler = bed_sampler(app)
        if sampler:
            await sampler.close()
        for printer in printers:
            printer.stop()
        inventory.flush()
        if not demo:
            await asyncio.to_thread(history.record, print_history.collect(printers))


app = FastAPI(
    title="Labtender",
    version="0.19.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


def healthy():
    return time.monotonic() - last_tick < 12


@app.middleware("http")
async def restrict(request: Request, call_next):
    dest = request.scope["server"][0]
    hosts = {"localhost", "127.0.0.1", *local, *config.get("hosts", [])}
    if request.headers.get("host", "").split(":")[
        0
    ].lower() not in hosts or not allowed(request.client.host, dest):
        return Response(status_code=403)
    if not healthy():
        return Response(status_code=503)
    response = await call_next(request)
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    )
    return response


@app.get("/api/v1/branding")
def branding():
    return config.get("branding", DEFAULT)


@app.get("/api/v1/access")
async def access(request: Request):
    return {"manage": can_manage(request)}


@app.get("/healthz")
def health():
    return {"status": "ok", "version": app.version, "online": sum(d["online"] for d in sample["devices"])}


@app.get("/api/v1/overview")
def overview():
    return sample


@app.get("/api/v1/devices")
def devices():
    return sample["devices"]


@app.get("/api/v1/devices/{device_id}")
def detail(device_id: str):
    for device in devices():
        if device["id"] == device_id:
            return device
    raise HTTPException(404)


@app.get("/api/v1/devices/{device_id}/live")
async def live(device_id: str, request: Request):
    p = next(
        (p for p in printers if p.info["id"] == device_id and isinstance(p, Printer)),
        None,
    )
    if not p or not runtime(p).stream:
        raise HTTPException(404)
    stopping = getattr(app.state, "stopping", lambda: False)

    def valid():
        return (
            not stopping()
            and healthy()
            and p in printers
            and allowed(request.client.host, request.scope["server"][0])
            and p.connected
            and time.time() - p.updated < 45
        )

    if not valid():
        raise HTTPException(503)
    # WebKit handles multipart/x-mixed-replace internally, hiding the frame
    # bytes from fetch(). Keep the native MJPEG representation for other clients.
    mime = "multipart/x-mixed-replace; boundary=frame"
    if runtime(p).stream == "fmp4":
        mime = "video/mp4"
    elif request.headers.get("accept") == "application/octet-stream":
        mime = "application/octet-stream"
    return StreamingResponse(
        p.camera.live(valid),
        media_type=mime,
        headers={"Vary": "Accept", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/v1/devices/{device_id}/snapshot")
async def snapshot(device_id: str, manual: bool = False):
    p = next((p for p in printers if p.info["id"] == device_id), None)
    if not isinstance(p, Printer) or not runtime(p).stream:
        raise HTTPException(404)
    if not p.snapshot()["online"]:
        raise HTTPException(503, "设备离线或遥测过期")
    try:
        image, stamp = await p.camera.get(manual)
    except OSError:
        raise HTTPException(503, "暂时无法获取画面") from None
    if p not in printers:
        raise HTTPException(404)
    return Response(
        image, media_type="image/jpeg", headers={"X-Captured-At": str(stamp)}
    )


@app.get("/api/v1/devices/{device_id}/job/{job_id}")
@app.get("/api/v1/devices/{device_id}/job/{job_id}/{part}")
async def job(device_id: str, job_id: str, part: str = "info"):
    if part not in {"cover", "top", "paths", "info"}:
        raise HTTPException(404)
    if (
        demo
        and job_id == "sample"
        and any(
            row["id"] == device_id and row.get("jobId") == job_id
            for row in sample["devices"]
        )
    ):
        if part == "info":
            return dict(
                filename="Gridfinity.gcode.3mf",
                plate=1,
                size=1500000,
                top=True,
                paths=True,
                grams=42.6,
                seconds=7200,
                filaments=[dict(type="PLA", grams=42.6, color="#24AC94")],
            )
        if part == "paths":
            return Response(
                "M83\n"
                + "".join(
                    f"L\nZ{layer/5}\nG1 X10 Y10\nG1 X90 Y10 E1\nG1 X90 Y80 E1\nG1 X10 Y80 E1\nG1 X10 Y10 E1\n"
                    for layer in range(1, 201)
                ),
                media_type="text/plain",
            )
        from fastapi.responses import FileResponse

        return FileResponse("dist/sample-" + part + ".svg")
    printer = next(
        (p for p in printers if isinstance(p, Printer) and p.info["id"] == device_id),
        None,
    )
    if printer is None or not runtime(printer).files:
        raise HTTPException(404)
    cache = printer.job
    try:
        obj = await cache.load(printer, job_id, part == "paths")
    except LookupError:
        raise HTTPException(404, "当前任务已变更") from None
    except ValueError:
        raise HTTPException(
            503, "暂时无法读取切片", headers={"Retry-After": "30"}
        ) from None
    if printer not in printers or not cache.current(printer, job_id):
        raise HTTPException(404)
    if part == "info":
        return obj.info
    if part == "paths":
        return Response(
            cache.path_data,
            media_type="text/plain",
            headers={"Content-Encoding": "gzip"},
        )
    image = obj.cover if part == "cover" else obj.top
    if not image:
        raise HTTPException(404)
    return Response(
        image, media_type="image/png", headers={"X-Content-Type-Options": "nosniff"}
    )


PREVIEW_PARTS = {"info", "cover", "top", "paths"}


def saved_preview(obj, part):
    if part == "info":
        return history.preview_info(obj)
    if part == "paths":
        return Response(history.paths.read(obj), media_type="text/plain",
                        headers={"Content-Encoding": "gzip"})
    image = obj.cover if part == "cover" else obj.top
    if not image:
        raise LookupError
    return Response(image, media_type="image/png",
                    headers={"X-Content-Type-Options": "nosniff"})


@app.get("/api/v1/devices/{device_id}/queue/{entry}")
@app.get("/api/v1/devices/{device_id}/queue/{entry}/{part}")
def queued_preview(device_id: str, entry: int, part: str = "info"):
    # Uploaded jobs have no history record. Only expose a verified local preview.
    if not 0 < entry < 2**63 or part not in PREVIEW_PARTS or not detail(device_id).get("canReprint"):
        raise HTTPException(404)
    try:
        return saved_preview(history.queued_upload(device_id, entry), part)
    except (LookupError, print_history.QueueConflict):
        raise HTTPException(404, "排队切片不可用") from None
    except Exception:
        raise HTTPException(503, "暂时无法读取排队切片") from None


@app.get("/api/v1/print-history/{record}/archive")
@app.get("/api/v1/print-history/{record}/archive/{part}")
def archived_job(record: int, part: str = "info"):
    if not 0 < record < 2**63 or part not in PREVIEW_PARTS | {"download"}:
        raise HTTPException(404)
    try:
        obj = history.archived(record)
        if part == "download":
            name = quote(obj.info["filename"], safe="")
            return Response(obj.buf.getvalue(), media_type="application/octet-stream",
                            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}",
                                     "X-Content-Type-Options": "nosniff"})
        return saved_preview(obj, part)
    except LookupError:
        raise HTTPException(404, "没有对应的切片归档") from None
    except Exception:
        raise HTTPException(503, "暂时无法读取切片归档") from None


@app.get("/api/v1/files")
async def files(request: Request):
    names = {d["id"]: d["name"] for d in sample.get("devices", [])}
    admin = getattr(app.state, "management", None)
    uploads = getattr(admin.state, "job_uploads", None) if admin else None
    staged = uploads.staged_files() if uploads and can_manage(request) else ()
    try:
        items = await asyncio.to_thread(history.files, names, staged)
    except (sqlite3.Error, ValueError, KeyError):
        raise HTTPException(503, "暂时无法读取文件列表") from None
    return dict(items=items, error=history.error) | nodes.source(identity)


@app.get("/api/v1/print-timeline")
async def print_timeline(days: int = Query(1, ge=1, le=7)):
    ids = [d["id"] for d in sample.get("devices", []) if d.get("kind") in ("3d", "photo")]
    try:
        result = await asyncio.to_thread(history.timeline, ids, time.time() - days * 86400)
    except sqlite3.Error:
        raise HTTPException(503, "暂时无法读取任务时间线") from None
    return result | nodes.source(identity)


@app.get("/api/v1/print-history")
async def print_records(
    device: str = "",
    q: str = Query("", max_length=128),
    before: int = Query(0, ge=0, le=2**63 - 1),
    limit: int = Query(20, ge=1, le=100),
):
    return await read_history(device=device, query=q.strip(), before=before, limit=limit)


@app.get("/api/v1/print-history/{record}")
async def print_record(record: int):
    if not 0 < record < 2**63:
        raise HTTPException(404)
    result = await read_history(record=record)
    if not result["items"]:
        raise HTTPException(404, "未找到任务记录")
    return result["items"][0]


async def read_history(**filters):
    online = {d["id"] for d in sample["devices"] if d["online"] and not d.get("jobsError")}
    try:
        prefixes = {d["id"]: family(d.get("serial")) for d in config.get("devices", [])}
        result = await asyncio.to_thread(history.page, online, prefixes=prefixes, **filters)
        for row in result["items"]:
            row.update(nodes.source(identity))
        return result
    except sqlite3.Error:
        raise HTTPException(503, "暂时无法读取打印历史") from None


@app.get("/api/v1/materials")
async def materials():
    result = inventory.response()
    for row in result["items"] + result["ribbons"]:
        row.update(nodes.source(identity))
    return result


@app.get("/api/v1/studio")
def studio():
    return dict(id=identity["studioId"], **config.get("branding", DEFAULT))


@app.get("/api/v1/locations")
def locations():
    return [
        dict(
            id=identity["locationId"],
            studioId=identity["studioId"],
            name=identity["locationName"],
        )
    ]


def directory(private=False):
    if not sample:
        raise HTTPException(503)
    return [
        nodes.describe(
            identity,
            config,
            sample,
            hardware,
            app.version,
            local,
            tail_state,
            demo=demo,
            private=private,
            online=healthy(),
            port=getattr(app.state, "dashboard_port", 8080),
        )
    ]


@app.get("/api/v1/nodes")
def list_nodes():
    return directory()


@app.get("/api/v1/nodes/{node_id}")
def node_detail(node_id: str):
    for item in directory():
        if item["nodeId"] == node_id:
            return item
    raise HTTPException(404)


@app.get("/api/v1/system")
def system():
    return sample["system"]


@app.get("/api/v1/events")
async def events(request: Request):
    async def stream():
        previous = None
        stopping = getattr(app.state, "stopping", lambda: False)
        while (
            not stopping()
            and healthy()
            and allowed(request.client.host, request.scope["server"][0])
        ):
            if previous != sample["timestamp"]:
                previous = sample["timestamp"]
                yield "data: " + json.dumps(sample) + "\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/manage.html")
async def private_page():
    raise HTTPException(404)


mcp = Gateway(app, can_manage, demo)
app.mount("/", StaticFiles(directory="dist", html=True, check_dir=False), name="ui")
