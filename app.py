import asyncio
import zlib
from camera import limited_preview
import atexit
import ipaddress
import itertools
import json
import os
import signal
import sqlite3
import socket
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import psutil
from fastapi import Query, FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import nodes
import peer_details
import mesh
import mesh_feed
import shared_devices
import studio_report
import studio_telemetry
import view_cache
import windows_host
from agent_mcp.gateway import Gateway
from admin import persist
import print_history
import file_folders
import history_match
import reprint
from branding import DEFAULT
from hms_catalog import family
from materials import Inventory, record, ribbon_batch
from printers import mapped_report, normalize, Printer
from telemetry import fresh_telemetry
from json_device import DEMO_DOCUMENT, extract
from device_adapters import adapter
from device_templates import (
    BUILTINS,
    catalog,
    LEGACY,
    prepare,
    public_info,
    supports,
    runtime,
    compile_template,
)
from photo import MODEL
from device_support import configured

mac_app = windows_host.bundled_mac()
home = (Path.home() / "Library/Application Support/Labtender" if mac_app else
        Path(os.environ["LABTENDER_DATA"]) if os.name == "nt" and "LABTENDER_DATA" in os.environ
        else Path.home() / ".config/labtender")
demo = os.getenv("LABTENDER_DEMO") == "1"
demo_since = time.time()
history = print_history.History(":memory:" if demo else home / "print-history.sqlite3")
inventory = Inventory(None if demo else home / "materials.json")
config = {} if demo else (windows_host.load(home, persist) if os.name == "nt" or mac_app
                          else json.loads((home / "config.json").read_bytes()))


@atexit.register
def close_history():
    # One shared database across the dashboard and management listeners.
    if history.db is not None:
        history.db.close()


def load_devices(config, home):
    templates = prepare(config)
    devices = []
    for row in configured(config):
        if row["enabled"] and row["templateId"] in templates:
            spec = templates[row["templateId"]]
            devices.append(adapter(row, spec, home, config["lan"]))
    return devices


def hardware_identities():
    center = getattr(globals().get("room"), "center", None)
    return {d["id"]: key for d in configured(config)
            if (key := shared_devices.fingerprint(d))} | (center.devices.identities() if center else {})


printers = load_devices(config, home)
inventory.bind_ribbons(hardware_identities())
identity = {}
room = mesh.Mesh(None if demo else home / "mesh.json", identity, persist)
hardware = nodes.hardware(demo)
tail_state = "Running" if demo else None
local = {}
peers = {}
tail_destination = None
tail_until = 0
sample = {}
last_tick = 0


# A process-local sequence orders authenticated frames across wall clock
# corrections. It is neither a host identifier nor an execution credential.
class Collected(dict):
    session = os.urandom(8).hex()
    sequence = itertools.count(1)

    def __init__(self, started, **data):
        super().__init__(data)
        # Receipt metadata must belong to this particular sample. It isn't
        # serialized with the public dashboard, or inherited by a replacement.
        self.started = started
        self.number = next(self.sequence)

    def age(self):
        return max(0, time.monotonic() - self.started)


def local_addresses():
    return {
        a.address: name
        for name, items in psutil.net_if_addrs().items()
        for a in items
        if a.family == socket.AF_INET
    }


def uplinks(addresses):
    # A laptop can change physical networks while keeping its overlay IP.
    # Never use this set to discover peers or authorize incoming requests.
    return frozenset((name, addr) for addr, name in addresses.items()
                     if not name.casefold().startswith(("tailscale", "utun", "awdl", "llw", "p2p"))
                     and (ip := ipaddress.IPv4Address(addr)) not in mesh.NET
                     and not ip.is_loopback and not ip.is_link_local)


def network():
    addrs = local_addresses()
    status = mesh.tail_status()
    here, visible = mesh.topology(status, addrs)
    if here:
        addrs[here.ip] = "tailscale0"
    online = {row["ID"] for row in status["Peer"].values()
              if isinstance(row, dict) and isinstance(row.get("ID"), str)
              and row.get("Online") is True} if here else set()
    verified = {p.ip: p.id for p in visible.values() if p.id in online}
    return addrs, verified, status.get("BackendState"), here, visible


def allowed(source, destination):
    if source == "127.0.0.1" and destination in ("127.0.0.1","localhost"):
        return True
    return bool(destination == tail_destination and local.get(destination) == "tailscale0"
                and time.monotonic() < tail_until and source in peers)


def dashboard_entry(request: Request):
    if mesh.TUNNEL in request.scope or not request.client:
        return False
    source = request.client.host
    dest, port = request.scope["server"]
    if not allowed(source, dest):
        return False
    if any(k == "forwarded" or k.startswith("x-forwarded-") or k == "x-real-ip" for k in request.headers):
        return False
    names = {"localhost", "127.0.0.1"} if dest in ("127.0.0.1","localhost") else {dest}
    host = request.headers.get("host", "").lower()
    expected = {f"{n}:{port}" for n in names} | (names if port in (None, 80) else set())
    if len(request.headers.getlist("host")) != 1 or host not in expected:
        return False
    # Dashboard access does not grant additional MCP rights.
    if request.scope.get("labtender.mcp") or request.scope.get("path","").startswith("/mcp"):
        return dest == "127.0.0.1"
    if dest not in ("127.0.0.1","localhost"):
        key = request.scope.setdefault("labtender.tail", peers[source])
        if key != peers[source]:
            return False
        request.scope["labtender.tail.valid"] = lambda: allowed(source, dest) and peers.get(source) == key
    return True


def can_manage(request: Request):
    if request.scope.get("labtender.mcp") or request.scope.get("path","").startswith("/mcp"):
        if config.get("lan_management") is not True:
            return False
    return dashboard_entry(request)


def metrics():
    ram, disk = psutil.virtual_memory(), psutil.disk_usage(str(home.anchor) or "/")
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
    for device in result:
        key = LEGACY[device["model"]]
        device.update(public_info(key, BUILTINS[key]))
    # User-created devices in the sandbox exercise the same readers and display
    # metadata as the fixed fixtures. No network activity or private files.
    templates = catalog(config)
    for row in configured(config):
        key = row.get("templateId")
        spec = templates.get(key)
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
    physical = hardware_identities()
    for pos, row in enumerate(devices):
        if row["kind"] == "photo":
            key = physical.get(row["id"])
            if not key and sources and pos < len(sources):
                key = shared_devices.fingerprint({"ipp_uuid": getattr(sources[pos], "ipp_uuid", None)})
            batches.append(ribbon_batch(row, key))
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


async def watch_network():
    """Never stall the local sampler on a slow tailscale status command."""
    global local, peers, tail_state, tail_destination, tail_until
    previous = None
    while True:
        try:
            local, peers, tail_state, here, visible = await asyncio.to_thread(network)
        except OSError:
            # Interface enumeration can race with sleep or a network switch.
            # Drop remote access until a fresh probe, while localhost stays up.
            local, peers, tail_state, here, visible = {}, {}, None, None, {}
        tail_destination = here.ip if here else None
        tail_until = time.monotonic() + 16
        room.update(here, visible, tail_state)
        current = uplinks(local)
        if previous is not None and current != previous:
            room.uplink_changed()
        previous = current
        # Keep the expensive Tailscale status query on its normal cadence.
        # An IP change can interrupt an old 24s dial before the next query.
        if not room.tls_enabled or not room.outbound_overlay:
            await asyncio.sleep(10)
            continue
        # Only enumerate local interfaces on this faster path. The status
        # command and its inbound authorization lifetime are unchanged.
        ticks = 20 if room.links else 5
        for tick in range(ticks):
            await asyncio.sleep(10 / ticks)
            if tick == ticks - 1:
                break
            try:
                observed = uplinks(await asyncio.to_thread(local_addresses))
                if observed == current:
                    continue
            except OSError:
                observed = frozenset()
            # Invalidate the old transport before a potentially slow status
            # command. Do not publish new inbound peers from an address hint.
            tail_until = 0
            room.uplink_changed()
            previous = observed
            break


async def collect():
    global sample, last_tick
    sampler = bed_sampler(app)
    while True:
        started = time.monotonic()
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
                    plans = await asyncio.to_thread(history.print_queues, [d["id"] for d in queued],
                                                    observations=True)
                    for d in queued:
                        if d["id"] in plans:
                            d["printQueue"] = plans[d["id"]]
                        else:
                            d["canReprint"] = False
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
        sample = Collected(
            started,
            brandingRevision=config.get("branding", DEFAULT)["revision"],
            system=system,
            devices=devices,
            demo=demo,
            timestamp=time.time(),
        )
        room.feed.collected(sample)
        room.chat.observe(devices)
        last_tick = time.monotonic()
        await asyncio.sleep(2)


async def warm_previews():
    next_cleanup = time.monotonic() + 60
    while True:
        await asyncio.sleep(5)
        if time.monotonic() >= next_cleanup and not history.error:
            next_cleanup = time.monotonic() + 3600
            try:
                if room and room.center and room.center.ready():
                    from studio_plans import Conflict
                    try:
                        await room.center.catalog.expire()
                    except (Conflict, HTTPException):
                        pass
                else:
                    await asyncio.to_thread(file_folders.expire, history)
            except (sqlite3.Error, ValueError, KeyError, TypeError):
                import logging
                logging.exception("Could not collect expired 3MF files")
        stats = sample.get("system", {})
        if (not history.error and stats.get("cpu", 100) < 60
                and stats.get("memoryAvailableMB", 0) >= 128 and stats.get("diskFreeGB", 0) >= 0.6):
            if history.previews:
                await asyncio.to_thread(history.warm_next)


@asynccontextmanager
async def lifespan(app):
    identity.update(nodes.initialize(None if demo else home / "node.json", persist))
    if not demo:
        await room.views.start()
        if room.center:
            room.center.catalog.inventory = inventory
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
    compute_task = asyncio.create_task(room.plugins.maintain()) if not demo and room.plugins else None
    discovery = None if demo else asyncio.create_task(watch_network())
    mesh_task = None if demo else asyncio.create_task(room.run())
    studio_task = asyncio.create_task(room.center.run()) if not demo and room.center else None
    syncing = asyncio.create_task(room.replication.run()) if room.replication else None
    room.live_readings = studio_telemetry.configured(room, home) if not demo and room.center else None
    live_task = asyncio.create_task(room.live_readings.run()) if room.live_readings else None
    task = asyncio.create_task(collect())
    replication = None if demo else asyncio.create_task(room.views.maintain())
    warmer = None if demo else asyncio.create_task(warm_previews())
    software = (asyncio.create_task(app.state.updates.run())
                if not demo and hasattr(app.state, "updates") else None)
    updater = None
    if not demo and hasattr(app.state, "management"):
        updater = asyncio.create_task(app.state.management.state.template_updates.run())
    recovery = None
    if not demo and hasattr(app.state, "recovery"):
        recovery = asyncio.create_task(app.state.recovery.run(lambda: local))

    def supervise(done):
        if not done.cancelled() and done.exception():
            # Fail closed and let systemd restart a failed collection loop.
            os.kill(os.getpid(), signal.SIGTERM)

    task.add_done_callback(supervise)
    if discovery:
        discovery.add_done_callback(supervise)
    try:
        while not sample:
            if task.done():
                task.result()
            await asyncio.sleep(0.05)
        async with mcp.run():
            yield
    finally:
        if discovery:
            discovery.cancel()
            with suppress(asyncio.CancelledError):
                await discovery
        if compute_task:
            compute_task.cancel()
            with suppress(asyncio.CancelledError):
                await compute_task
        if live_task:
            live_task.cancel()
            await asyncio.gather(live_task, return_exceptions=True)
            room.live_readings = None
        if studio_task:
            studio_task.cancel()
            with suppress(asyncio.CancelledError):
                await studio_task
        if room.files:
            await room.files.close()
        if room.plugins:
            await room.plugins.close()
        if syncing:
            syncing.cancel()
            with suppress(asyncio.CancelledError):
                await syncing
        if replication:
            replication.cancel()
            with suppress(asyncio.CancelledError):
                await replication
        if mesh_task:
            mesh_task.cancel()
            with suppress(asyncio.CancelledError):
                await mesh_task
            await room.views.close()
        if warmer:
            warmer.cancel()
            with suppress(asyncio.CancelledError):
                await warmer
        if software:
            software.cancel()
            with suppress(asyncio.CancelledError):
                await software
        if updater:
            updater.cancel()
            with suppress(asyncio.CancelledError):
                await updater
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
    version="0.31.57",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


def healthy():
    return time.monotonic() - last_tick < 12


@app.middleware("http")
async def restrict(request: Request, call_next):
    if mesh.TUNNEL not in request.scope and not dashboard_entry(request):
        return Response(status_code=403)
    if not healthy():
        return Response(status_code=503)
    response = await call_next(request)
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    )
    if request.url.path.startswith("/assets/step.worker-") and request.url.path.endswith(".js"):
        response.headers["Content-Security-Policy"] += "; script-src 'self' 'wasm-unsafe-eval'"
    return response


@app.get("/api/v1/branding")
def branding():
    return config.get("branding", DEFAULT)


@app.get("/api/v1/access")
async def access(request: Request):
    return {"manage": can_manage(request)}


@app.get("/mcp/route")
def mcp_route(request: Request, nonce: str = "", node: str = "", tag: str = ""):
    # Only loopback may issue a proof. The configured host only verifies it.
    if demo or not can_manage(request) or not mesh.NODE.fullmatch(nonce):
        raise HTTPException(403)
    here = identity["nodeId"]
    if not node:
        return {"node": here}
    if not mesh.NODE.fullmatch(node) or node == here:
        raise HTTPException(400)
    link = next((v for k, v in room.links.items() if v["node"] == node and room.connected(k)), None)
    if not link:
        raise HTTPException(403)
    sender, receiver = (node, here) if tag else (here, node)
    expected = mesh.proof(room.key, link["key"], sender, receiver, "MCP-ENTRY", "", "", "", nonce, "")
    if tag:
        if not mesh.KEY.fullmatch(tag) or not mesh.hmac.compare_digest(tag, expected):
            raise HTTPException(403)
        return {"verified": node}
    if request.client.host != "127.0.0.1":
        raise HTTPException(403)
    return {"node": here, "tag": expected}


@app.get("/healthz")
def health():
    return {"status": "ok", "version": app.version, "online": sum(d["online"] for d in sample["devices"])}


def sample_key():
    return getattr(sample, "number", None), sample["timestamp"]


def dashboard_sample(request):
    view = sample
    observations = view.get("devices", [])
    if (center := getattr(room, "center", None)) and center.ready():
        observations = center.devices.observations(observations)
        view = view | dict(devices=observations)
    if mesh.TUNNEL in request.scope:
        data = dict(devices=observations, timestamp=sample["timestamp"])
        if isinstance(sample, Collected) and (mesh.CALLER in request.scope or request.scope.get("labtender.shortcut")):
            data["sampleClock"] = dict(session=sample.session, number=sample.number, age=sample.age())
        if request.scope.get("labtender.shortcut"):
            rows = shared_devices.shared_rows(observations, room.shared.identities()) if room.shared else observations
            return data | dict(devices=mesh.studio.project(rows, identity["nodeId"]))
        if room.plugins and mesh.CALLER in request.scope:
            data["capabilities"] = room.plugins.capabilities()
        if room.shared and mesh.CALLER in request.scope:
            data["devices"] = shared_devices.shared_rows(observations, room.shared.identities())
        if room.replication and mesh.CALLER in request.scope:
            # A down-level peer ignores this field. Never include other peers
            # in it. A sensor error must not interrupt existing device rows.
            data["host"] = None
            with suppress(ValueError, TypeError, KeyError, AttributeError, OverflowError):
                data["host"] = peer_details.profile(
                    directory()[0], app.state.updates.status(), room.replication.own,
                    room.replication.receipt(request.scope[mesh.CALLER]))
        data.update(room.advertisement(request.scope))
        return data
    # Only the local, management-capable dashboard gets the joint view.
    # Mesh callers receive a bounded directory only on authenticated polls.
    if request.scope.get("labtender.mcp") and can_manage(request) and not demo:
        # Owner-qualified IDs stay stable when the client changes its entry point.
        owned = [d | dict(id="@" + identity["nodeId"] + ":" + d["id"],
                          meshHost=identity["name"])
                 for d in shared_devices.shared_rows(observations, room.shared.identities() if room.shared else {})]
        rows = shared_devices.aggregate(owned, room.devices(),
                                        {d["id"]: d.get("physical") for d in owned}, identity["name"])
        return view | dict(devices=rows, sharedNodes=room.shared_nodes(),
                             entryNode=identity["nodeId"])
    if ((room.links or room.center and room.center.ready()) and mesh.TUNNEL not in request.scope and not request.scope.get("labtender.mcp")
            and can_manage(request)):
        name = identity.get("name", "本机")
        remote = room.devices(dashboard=True)
        rows = (room.center.catalog.dashboard(observations, remote, name) if room.center else
                shared_devices.aggregate(observations, remote,
                                         room.shared.identities() if room.shared else {}, name))
        # An offline studio alias may have only a model and no live template.
        # Restore the illustration without reviving panels or device controls.
        for row in rows:
            if (row.get("studioPhysical") and row.get("kind") == "3d" and "openFrame" not in row
                    and isinstance(row.get("model"), str)):
                row["openFrame"] = supports(row["model"], "openFrame")
        if any(d.get("studioPhysical") and not d.get("online") for d in rows):
            room.passive.view.display(rows)
        return view | dict(hostName=identity.get("name"), devices=rows,
            studioTasks=bool(room.center and room.center.ready()),
            libraryScope=room.center.library_scope() if room.center else None,
            sharedNodes=room.shared_nodes(dashboard=True), snapshotNodes=room.snapshot_nodes(),
            viewScope=room.views.scope(), viewPending=room.views.pending_ids(),
        )
    return view | dict(hostName=identity.get("name")) if can_manage(request) else view


@app.get("/api/v1/overview")
async def overview(request: Request, response: Response = None):
    # Only authenticated peer polls can negotiate the compact transport.
    paired = mesh.CALLER in request.scope and request.scope.get(mesh.TUNNEL, lambda: False)()
    if paired and request.headers.get("accept") == mesh.FEED:
        delta = request.headers.get("x-lab-delta") == "1"
        push = (delta and isinstance(sample, Collected) and request.headers.get("x-lab-relay") == "1"
                and request.scope["query_string"] == mesh.studio.QUERY.encode()
                and not request.scope.get("labtender.shortcut"))

        passive = push and request.headers.get("x-lab-passive") == "1"

        async def updates():
            encoder = mesh.StatusEncoder(delta, relay=push)
            previous = revision = local_frame = None
            while request.scope[mesh.TUNNEL]() and healthy():
                signal = room.feed.changed
                extension = (room.passive.outgoing(request.scope[mesh.CALLER], overlay=request.scope.get(mesh.OVERLAY))
                             if passive else None)
                data = None
                if sample_key() != previous:
                    previous = sample_key()
                    data = dashboard_sample(request)
                    if push:
                        local_frame = data
                        revision = mesh_feed.revision(data.get("studio", {})), extension
                elif push:
                    # Coalesce changes across neighbors, excluding the receiver's
                    # own branch. Never manufacture a new local collection time.
                    directory = room.studio.advertise(request.scope[mesh.CALLER])
                    current = mesh_feed.revision(directory), extension
                    if current != revision:
                        revision = current
                        data = dict(local_frame, relayOnly=True, studio=directory)
                if data is not None:
                    if extension:
                        data = dict(data, passive=extension)
                    chunk = zlib.compress(encoder.encode(data), 1)
                    if push:
                        room.feed.timing.advertised(room.links[request.scope[mesh.CALLER]]["node"],
                                                    data.get("studio", {}))
                    yield len(chunk).to_bytes(4, "big") + chunk
                if push:
                    await mesh_feed.wait_for_change(signal, timeout=mesh_feed.PERIOD)
                    if signal.is_set():
                        await asyncio.sleep(mesh_feed.COALESCE)
                else:
                    await asyncio.sleep(2)
        return StreamingResponse(updates(), media_type=mesh.FEED, headers={"x-lab-delta":"1"} if delta else {})
    data = dashboard_sample(request)
    if paired and request.headers.get("accept") == mesh.COMPACT:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        return Response(zlib.compress(raw, 1), media_type=mesh.COMPACT)
    if (response is not None and isinstance(sample, Collected) and mesh.TUNNEL not in request.scope
            and not request.scope.get("labtender.mcp")):
        response.headers["X-Lab-Sample-Age"] = str(sample.age())
    return data


@app.get("/api/v1/devices")
def devices():
    return sample["devices"]


def device_sample(device_id: str):
    for device in devices():
        if device["id"] == device_id:
            return device
    raise HTTPException(404)


@app.get("/api/v1/devices/{device_id}")
def detail(device_id: str, request: Request):
    device = device_sample(device_id)
    if request.scope.get("labtender.mcp") and device.get("canReprint") and not demo:
        try:
            return device | dict(printQueue=history.queue_details(device_id))
        except (sqlite3.Error, print_history.QueueConflict, ValueError, KeyError):
            raise HTTPException(503, "无法核对队列文件") from None
    return device


def camera_ready(p):
    with p.lock:
        return p.connected and p.client.verified and fresh_telemetry(p)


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
            and (request.scope[mesh.TUNNEL]() if mesh.TUNNEL in request.scope
                 else allowed(request.client.host, request.scope["server"][0]))
            and camera_ready(p)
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
    stream = p.camera.live(valid)
    slow = request.headers.get("x-lab-slow") == "1"
    if (request.scope.get(mesh.OVERLAY) or slow) and runtime(p).stream == "mjpeg":
        stream = limited_preview(stream, slow)
    return StreamingResponse(
        stream,
        media_type=mime,
        headers={"Vary": "Accept", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/v1/devices/{device_id}/snapshot")
async def snapshot(device_id: str, manual: bool = False):
    p = next((p for p in printers if p.info["id"] == device_id), None)
    if not isinstance(p, Printer) or not runtime(p).stream:
        raise HTTPException(404)
    if not p.snapshot()["online"] or not camera_ready(p):
        raise HTTPException(503, "设备离线或遥测过期")
    try:
        image, stamp = await p.camera.get(manual)
    except OSError:
        raise HTTPException(503, "暂时无法获取画面") from None
    if p not in printers:
        raise HTTPException(404)
    if not camera_ready(p):
        raise HTTPException(503, "设备离线或遥测过期")
    return Response(
        image, media_type="image/jpeg", headers={"X-Captured-At": str(stamp)}
    )


@app.get("/api/v1/devices/{device_id}/job/{job_id}")
@app.get("/api/v1/devices/{device_id}/job/{job_id}/{part}")
async def job(device_id: str, job_id: str, part: str = "info"):
    if part not in {"cover", "top", "paths", "info", "timeline"}:
        raise HTTPException(404)
    if (
        demo
        and job_id == "sample"
        and any(
            row["id"] == device_id and row.get("jobId") == job_id
            for row in sample["devices"]
        )
    ):
        if part == "timeline":
            return dict(filaments=[dict(id=1, type="PLA", color="24AC94")], preview=dict(paths=True,plate=1,filaments=[dict(id=1, grams=42.6, color="#24AC94")]))
        if part == "info":
            return dict(
                filename="Gridfinity.gcode.3mf",
                bedBounds=[0, 0, 256, 256],
                bedType="Textured PEI Plate", printerModel="Bambu Lab A1",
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
    if part == "info":
        info = await asyncio.to_thread(history.preview_info, obj)
    elif part == "timeline":
        if not cache.current(printer, job_id):
            raise HTTPException(404)
        info = await asyncio.to_thread(history.job_timeline, device_id, cache.identity[0], obj)
    if printer not in printers or not cache.current(printer, job_id):
        raise HTTPException(404)
    if part in ("timeline", "info"):
        return info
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
    if not 0 < entry < 2**63 or part not in PREVIEW_PARTS or not device_sample(device_id).get("canReprint"):
        raise HTTPException(404)
    try:
        return saved_preview(history.queued_upload(device_id, entry), part)
    except (LookupError, print_history.QueueConflict):
        raise HTTPException(404, "排队切片不可用") from None
    except Exception:
        raise HTTPException(503, "暂时无法读取排队切片") from None


@app.get("/api/v1/print-history/{record}/archive")
@app.get("/api/v1/print-history/{record}/archive/{part}")
async def archived_job(record: int, part: str = "info", request: Request = None):
    if not 0 < record < 2**63 or part not in PREVIEW_PARTS | {"download"}:
        raise HTTPException(404)
    try:
        if record >= 1 << 48:
            if not (request and mesh.TUNNEL not in request.scope and can_manage(request)
                    and room.center and room.center.ready()):
                raise LookupError
            center, channel = room.center, room.center.channel
            entry = center.catalog.event(record)
            sha = ((entry["value"]["row"].get("slice") or {}).get("sha256") if entry else None)
            if not sha or sha not in center.catalog.files():
                raise LookupError
            if not center.vault.has(sha):
                await center.content.read(sha)
            obj = await asyncio.to_thread(center.catalog.archive, record)
        else:
            obj = await asyncio.to_thread(history.archived, record)
        result = (reprint.download(obj.buf.getvalue(), obj.info["filename"]) if part == "download"
                  else await asyncio.to_thread(saved_preview, obj, part))
        if record >= 1 << 48 and (not center.ready() or center.channel is not channel
                                  or sha not in center.catalog.files()):
            raise LookupError
        if room and room.center and room.center.ready() and obj.info["sha256"] in room.center.state.directory.retired:
            raise LookupError
        return result
    except LookupError:
        raise HTTPException(404, "没有对应的切片归档") from None
    except Exception:
        raise HTTPException(503, "暂时无法读取切片归档") from None


@app.get("/api/v1/files")
async def files(request: Request, response: Response):
    names = {d["id"]: d["name"] for d in sample.get("devices", [])}
    admin = getattr(app.state, "management", None)
    uploads = getattr(admin.state, "job_uploads", None) if admin else None
    peer = mesh.TUNNEL in request.scope and request.scope[mesh.TUNNEL]()
    manager = not peer and can_manage(request)
    library_scope = room.center.library_scope() if manager and room.center else None
    staged = uploads.staged_files() if uploads and (manager or peer) else ()
    extra = {}
    try:
        items = await asyncio.to_thread(history.files, names, staged, retained=manager)
        if peer:
            items = await asyncio.to_thread(history_match.visible, history, items)
            if not request.scope.get("labtender.mcp"):
                extra["filedSlices"] = await asyncio.to_thread(file_folders.filed_slices, history)
            if room.files and getattr(room, "replication", None):
                extra["verifiedCopies"] = room.files.verified_copies()
            extra["studioPins"] = await asyncio.to_thread(file_folders.pin_catalog, history)
        if manager:
            if room.files:
                mode = view_cache.mode(request)
                sync = {}
                items, extra["cache"], extra["partial"] = await room.files.merged(items, mode=mode, sync=sync)
                if mode:
                    extra["sync"] = sync
                    response.headers.update(view_cache.View(refreshing=bool(sync.get("refreshing"))).headers())
            extra["organization"] = await asyncio.to_thread(file_folders.read, history, references=True)
            if room.center and room.center.ready():
                room.center.catalog.organization(extra["organization"])
        if room.center and room.center.ready():
            retired = room.center.state.directory.retired
            items = [f for f in items if f["sha256"] not in retired]
            if peer:
                extra["filedSlices"] = [f for f in extra.get("filedSlices", []) if f[0] not in retired]
        if room.files:
            await room.files.annotate(items)
        if manager and (not can_manage(request) or
                        library_scope != (room.center.library_scope() if room.center else None)):
            raise HTTPException(403, "工作室授权已变化，请重新读取文件")
        if library_scope and not request.scope.get("labtender.mcp"):
            # Never accept titles from a merged row. A local draft or a peer
            # can have the same digest but a private name or a different URL.
            extra["libraryScope"] = library_scope
            titles = extra["studioTitles"] = {}
            owned = room.center.catalog.files()
            tree = room.center.state.directory
            org = extra["organization"]
            for item in items:
                sha = item["sha256"]
                record = owned.get(sha)
                if (not record or record["scope"] != "studio" or record.get("deleted")
                        or record["value"].get("trash") or sha in tree.retired or sha in tree.trash
                        or sha in org.get("trash", {}) or tree.hidden_by(tree.placements.get(sha))):
                    continue
                # Before the directory is seeded a local hidden folder has
                # no corresponding studio path to validate.
                if org.get("hidden") and org["placements"].get(sha) != tree.placements.get(sha):
                    continue
                uses = record["value"]["file"].get("uses", [])
                if uses:
                    title = tree.names.get(sha) or uses[0].get("original") or uses[0].get("filename")
                    if isinstance(title, str) and title:
                        titles[sha] = title
    except (sqlite3.Error, ValueError, KeyError):
        raise HTTPException(503, "暂时无法读取文件列表") from None
    return await view_cache.respond(request, dict(items=items, error=history.error, **extra) | nodes.source(identity))


async def telegram_daily(day):
    from datetime import datetime, timedelta
    start = int(datetime.combine(day, datetime.min.time()).timestamp())
    end = int(datetime.combine(day + timedelta(days=1), datetime.min.time()).timestamp())
    sources, status = await studio_report.sources_for(history, hardware_identities(), room, report_printers())
    runs = [row for row in studio_report.distinct(sources) if start <= row[0].ended < end]
    stats = studio_report.summarize(runs, start)
    return (f"{day} 工作室战报（已同步记录）\n完成 {stats['finished']} 盘 · 失败 {stats['failed']} 盘"
            f" · 取消 {stats['cancelled']} 盘")


async def telegram_details(card, detail, want_cover):
    import telegram_cards
    import supply_records

    node, device, key = card["node"], card["device"], card["key"]
    local = node == room.identity["nodeId"]
    pk = None if local else room.compute_member(node)
    if not local and (not pk or not room.chat.active(pk)):
        return
    if card["type"] == "material" and key.startswith(("roll:", "source:", "ribbon:")):
        if local:
            catalog = inventory.response(None if demo else {d["id"] for d in configured(config)})
        else:
            cached = await room.views.lookup(pk, "materials")
            if not cached:
                return
            catalog = json.loads(cached.data)
        for item in catalog.get("items", []) + catalog.get("ribbons", []):
            if key.startswith("ribbon:"):
                match = item.get("physical") and key == f"ribbon:{item['physical']}:{item.get('slot')}"
            elif key.startswith("roll:"):
                match = item.get("identified") and item.get("id") == key[5:]
            else:
                match = item.get("id") == key[7:]
            if match:
                detail["remaining"] = item.get("remaining")
                break
        return
    rows = sample["devices"] if local else room.devices(dashboard=True)
    target = device if local else f"@{node}:{device}"
    row = next((d for d in rows if d["id"] == target), None)
    if not row:
        return
    if card["type"] == "device":
        detail["online"] = row.get("online", False)
    elif card["type"] == "material":
        for tray in row.get("materials") or []:
            name = tray.get("materialName") or tray.get("type")
            if (tray.get("label") == key and name and card["label"].startswith(key+" · "+name+" · ")
                    and (not tray.get("color") or "#"+tray["color"][:6].lower() in card["label"].lower())):
                detail["remaining"] = tray.get("remaining")
                break
    elif card["type"] == "task":
        idx = int(key)
        path = "/api/v1/print-history/" + key
        if local:
            item = await print_record(idx)
        else:
            cache = await room.views.lookup(pk, view_cache.history_slot(device, 0))
            item = next((i for i in json.loads(cache.data)["items"] if i["id"] == idx), None) if cache else None
            if not item:
                item = json.loads(await room.file_request(pk, path, 512000))
        if item["device"] != device or item["id"] != idx:
            return
        detail.update(state=item["state"], slice=item.get("slice"))
        async def cost():
            if local:
                values = await asyncio.to_thread(supply_records.estimates, history, device, [idx],
                                                 config.get("materialPrices", {}))
                value = values.get(idx)
            else:
                values = json.loads(await room.file_request(pk, "/manage/history-links/costs", 8192,
                                    query=f"device={device}&ids={key}"))
                value = values.get(key)
            if value:
                detail["estimatedCost"] = (("部分 " if value.get("partial") else "") +
                    ("推断 " if value.get("inferred") else "") + f"约 ¥{value['amount']:.2f}")
        async def cover():
            if want_cover and item.get("archived"):
                raw = ((await asyncio.to_thread(archived_job, idx, "cover")).body if local else
                       await room.file_request(pk, path+"/archive/cover", 4000000))
                detail["photo"] = await asyncio.to_thread(telegram_cards.jpeg, raw)
        await asyncio.gather(cost(), cover(), return_exceptions=True)


room.chat.bridge.card_details = telegram_details
room.chat.bridge.report = telegram_daily


def report_printers():
    physical = hardware_identities()
    return {studio_report._digest(d["id"]): studio_report.Printer(
        name=d["name"][:128], site=(identity.get("locationName") or "地点未知")[:128],
        physical=physical.get(d["id"])) for d in sample.get("devices", []) if d.get("kind") == "3d"}


@app.get(mesh.REPORT)
async def report_source(request: Request):
    if mesh.CALLER not in request.scope or not request.scope.get(mesh.TUNNEL, lambda: False)():
        raise HTTPException(403)
    source = await asyncio.to_thread(studio_report.local, history, hardware_identities(), report_printers())
    version = request.query_params.get("v")
    if version == "3":
        return await view_cache.respond(request, source)
    # Downlevel consumers reject unknown fields. Do not let them treat
    # unconfirmed planned colours or rolls as actual supplies.
    for run in source.rows:
        if run.supply:
            run.rolls = []
            if run.detail:
                run.detail.materials = []
                run.detail.colors = []
    if version == "2":
        return await view_cache.respond(request, source.model_dump(exclude={"rows": {"__all__": {
            "supply": True, "inferred": True,
            "detail": {"extrusion": True, "materials": {"__all__": {"filament", "nozzle"}}}}}}))
    return source.model_dump(exclude={"printers": True, "rows": {"__all__": {
        "supply": True, "inferred": True, "rolls": True, "detail": {"model", "support", "materials", "extrusion"}}}})


@app.get("/api/v1/studio-report")
async def report_summary(request: Request, response: Response, offset: int = Query(480, ge=-840, le=840), month: int = Query(ge=0, le=10**11),
                         week: int = Query(ge=0, le=10**11)):
    shared = (mesh.TUNNEL not in request.scope and not request.scope.get("labtender.mcp")
              and can_manage(request))
    mode = view_cache.mode(request) if shared else None
    data = await studio_report.report(history, hardware_identities(), room if shared else None, month, week,
                                      report_printers(), config.get("materialPrices", {}) if shared else {}, offset,
                                      mode=mode)
    if mode:
        response.headers.update(view_cache.View(refreshing=bool(data["sync"]["refreshing"])).headers())
    return data


@app.get("/api/v1/print-timeline")
async def print_timeline(request: Request, days: int = Query(1, ge=1, le=7)):
    ids = [d["id"] for d in sample.get("devices", []) if d.get("kind") in ("3d", "photo")]
    since = time.time() - days * 86400
    try:
        result = await asyncio.to_thread(history.timeline, ids, since)
    except sqlite3.Error:
        result = dict(items=[], error=True)
    if (room.center and room.center.ready() and mesh.TUNNEL not in request.scope
            and not request.scope.get("labtender.mcp") and can_manage(request)):
        result = room.center.catalog.timeline(result, since)
    if result.get("error") and not result.get("items") and "more" not in result:
        raise HTTPException(503, "暂时无法读取任务时间线")
    return await view_cache.respond(request, result | nodes.source(identity))


@app.get("/api/v1/print-history")
async def print_records(
    request: Request,
    device: str = "",
    q: str = Query("", max_length=128),
    before: int = Query(0, ge=0, le=2**63 - 1),
    limit: int = Query(20, ge=1, le=100),
):
    return await view_cache.respond(request, await read_history(device=device, query=q.strip(), before=before, limit=limit))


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
        prefixes = {d["id"]: family(d.get("serial")) for d in configured(config)}
        result = await asyncio.to_thread(history.page, online, prefixes=prefixes, **filters)
        for row in result["items"]:
            row.update(nodes.source(identity))
        return result
    except sqlite3.Error:
        raise HTTPException(503, "暂时无法读取打印历史") from None


@app.get("/api/v1/materials")
async def materials(request: Request):
    result = inventory.response(None if demo else {d["id"] for d in configured(config)})
    if (room.center and room.center.ready() and mesh.TUNNEL not in request.scope and can_manage(request)):
        result = room.center.catalog.materials(result)
    prices = config.get("materialPrices", {})
    for row in result["items"] + result["ribbons"]:
        amount = prices.get(row["id"])
        row.update(nodes.source(identity), pricePerGram=amount / 1000 if amount is not None else None)
    return await view_cache.respond(request, result | nodes.source(identity))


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
            room.tailscale_proxy or tail_state,
            demo=demo,
            private=private,
            online=healthy(),
            port=getattr(app.state, "dashboard_port", 8080),
        ) | ({"role": "shared"} if private and room.links else {})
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
        encoder = mesh.StatusEncoder(request.query_params.get("delta") == "1")
        previous = progress = observed = None
        stopping = getattr(app.state, "stopping", lambda: False)
        while (
            not stopping()
            and healthy()
            and allowed(request.client.host, request.scope["server"][0])
        ):
            changed = room.views.completed if encoder.delta and room.links and can_manage(request) else None
            feed = getattr(room, "feed", None) if room.links and can_manage(request) else None
            signal = feed.dashboard if feed else None
            if previous != sample_key() or observed is not signal:
                previous, observed = sample_key(), signal
                data = dashboard_sample(request)
                if isinstance(sample, Collected):
                    data = data | dict(sampleAge=sample.age())
                raw = encoder.encode(data)
                yield b"data: " + raw + b"\n\n"
            elif changed and changed is not progress:
                # Completing a directory read does not make telemetry fresher.
                yield b"event: views\ndata: " + mesh.encode_status(room.views.pending_ids()) + b"\n\n"
            progress = changed
            if signal:
                await mesh_feed.wait_for_change(signal, timeout=1, views=progress)
                if signal.is_set() or (progress and progress.is_set()):
                    await asyncio.sleep(mesh_feed.COALESCE)
            elif progress:
                with suppress(TimeoutError):
                    async with asyncio.timeout(1):
                        await progress.wait()
                    await asyncio.sleep(.06)  # coalesce a burst of hosts
            else:
                await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@app.get("/manage.html")
async def private_page():
    raise HTTPException(404)


app.state.mcp_identity = identity
mcp = Gateway(app, can_manage, demo)
app.mount("/", StaticFiles(directory="dist", html=True, check_dir=False), name="ui")
