import asyncio
import ipaddress
import json
import os
import signal
import socket
import subprocess
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import psutil
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from printers import Printer, normalize

home = Path.home() / ".config/labtender"
demo = os.getenv("LABTENDER_DEMO") == "1"
config = {} if demo else json.loads((home / "config.json").read_text())
printers = [Printer(p, home / "printer.cer") for p in config.get("devices", [])]
local = {}
peers = set()
sample = {}
last_tick = 0


def own_peers(status):
    owner = status["Self"]["UserID"]
    if not owner or status["BackendState"] != "Running" or status["Self"].get("Tags"):
        return set()
    return {ip for peer in status["Peer"].values()
            if peer.get("UserID") == owner and not peer.get("Tags")
            for ip in peer["TailscaleIPs"]}


def network():
    addrs = {a.address: name for name, items in psutil.net_if_addrs().items()
             for a in items if a.family == socket.AF_INET}
    try:
        status = json.loads(subprocess.check_output(["tailscale", "status", "--json"], timeout=3))
        return addrs, own_peers(status)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return addrs, set()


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


def metrics():
    ram, disk = psutil.virtual_memory(), psutil.disk_usage("/")
    sensor = Path("/sys/class/thermal/thermal_zone0/temp")
    try:
        temp = round(int(sensor.read_text()) / 1000, 1)
    except (OSError, ValueError):
        temp = None
    return dict(cpu=psutil.cpu_percent(), temperature=temp, ram=ram.percent,
                memoryMB=round(ram.total / 2**20), disk=disk.percent,
                diskGB=round(disk.total / 2**30, 1), uptime=int(time.time()-psutil.boot_time()))


def fixtures():
    result = []
    for index, model in enumerate(("A1", "X2D")):
        patch = dict(gcode_state="RUNNING" if not index else "IDLE",
                     nozzle_temper=218 if not index else 26, nozzle_target_temper=220 if not index else 0,
                     bed_temper=60 if not index else 25, bed_target_temper=60 if not index else 0)
        if not index:
            patch.update(mc_percent=68, subtask_name="Gridfinity · 模块收纳盒", layer_num=136,
                         total_layer_num=200, mc_remaining_time=42)
        else:
            patch.update(chamber_temper=28)
        colors = ["FEAA43FF", "253848FF", "77C8AEFF", "F3EFE5FF"] if not index else ["ED715CFF", "9E90E7FF", "4682CEFF", None]
        patch["ams"] = dict(tray_now="0" if not index else "255", ams=[dict(id="0", tray=[
            dict(id=str(i), tray_color=color, tray_type="PLA" if color else None) for i, color in enumerate(colors)])])
        result.append(dict(id=model.lower(), name="Bambu Lab "+model, online=True,
                           connection="live", updated=time.time(), **normalize(patch)))
    return result


async def collect():
    global local, peers, sample, last_tick
    next_check = 0
    while True:
        if not demo and time.monotonic() >= next_check:
            local, peers = await asyncio.to_thread(network)
            next_check = time.monotonic() + 10
        devices = fixtures() if demo else [p.snapshot() for p in printers]
        system = (dict(cpu=12, temperature=46.2, ram=36, memoryMB=905, disk=42,
                       diskGB=14.6, uptime=1075200) if demo else metrics())
        sample = dict(system=system, devices=devices, demo=demo, timestamp=time.time())
        last_tick = time.monotonic()
        await asyncio.sleep(2)


@asynccontextmanager
async def lifespan(app):
    for printer in printers:
        printer.start()
    task = asyncio.create_task(collect())
    def supervise(done):
        if not done.cancelled() and done.exception():
            # Fail closed and let systemd restart a failed collection loop.
            os.kill(os.getpid(), signal.SIGTERM)
    task.add_done_callback(supervise)
    try:
        while not sample:
            if task.done():
                task.result()
            await asyncio.sleep(.05)
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        for printer in printers:
            printer.stop()


app = FastAPI(title="Labtender", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None)


def healthy():
    return time.monotonic() - last_tick < 12


@app.middleware("http")
async def restrict(request: Request, call_next):
    dest = request.scope["server"][0]
    hosts = {"localhost", "127.0.0.1", *local, *config.get("hosts", [])}
    if request.headers.get("host", "").split(":")[0].lower() not in hosts or not allowed(request.client.host, dest):
        return Response(status_code=403)
    if not healthy():
        return Response(status_code=503)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    return response


@app.get("/healthz")
def health():
    return {"status": "ok", "online": sum(d["online"] for d in sample["devices"])}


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


@app.get("/api/v1/system")
def system():
    return sample["system"]


@app.get("/api/v1/events")
async def events(request: Request):
    async def stream():
        previous = None
        while healthy() and allowed(request.client.host, request.scope["server"][0]):
            if previous != sample["timestamp"]:
                previous = sample["timestamp"]
                yield "data: " + json.dumps(sample) + "\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(stream(), media_type="text/event-stream")


app.mount("/", StaticFiles(directory="dist", html=True, check_dir=False), name="ui")
