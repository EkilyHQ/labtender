"""Local, read-only protocol implementations. Never load code from a template."""

import asyncio
import windows_host
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from cnc import CNC
from device_templates import compile_template, public_info
from json_device import DEMO_DOCUMENT, JsonDevice, extract
from photo import Photo
from printers import Printer


@dataclass(frozen=True)
class Driver:
    inputs: tuple[str, ...]
    create: Callable[[dict, dict, Path, str], object]
    inspect: Callable[..., Awaitable[dict]]
    simulate: Callable[[dict, dict], dict]
    required: str


async def wait_online(device):
    for _ in range(60):
        if device.snapshot()["online"]:
            return True
        await asyncio.sleep(0.2)
    return device.snapshot()["online"]


async def inspect_bambu(device, camera):
    telemetry = await wait_online(device)
    camera = camera and device.profile.stream is not None
    if camera and telemetry:
        try:
            await device.camera.get()
        except OSError:
            pass
    return dict(
        identity=device.client.verified,
        mqtt=device.connected,
        telemetry=telemetry,
        camera=device.camera.available if camera and telemetry else None,
    )


async def inspect_ipp(device, camera):
    online = await wait_online(device)
    return dict(identity=online, ipp=online)


async def inspect_broadcast(device, camera):
    return dict(broadcast=await wait_online(device))


async def inspect_json(device, camera):
    await asyncio.wait_for(device.ready.wait(), 7)
    return dict(json=device.received, fields=device.snapshot()["online"])


def demo_bambu(row, spec):
    ok = row.get("code") != "00000000"
    return dict(
        identity=True,
        mqtt=ok,
        telemetry=ok,
        camera=ok if spec["options"]["camera"] != "none" else None,
    )


def demo_json(row, spec):
    metrics = extract(DEMO_DOCUMENT, spec["metrics"])
    return dict(json=True, fields=any(m["value"] is not None for m in metrics))


DRIVERS = {
    "bambu": Driver(
        ("host", "serial", "code", "certificate_sha256"),
        lambda row, spec, home, lan: Printer(
            row, Path(__file__).with_name("printer.cer") if os.name == "nt" or windows_host.bundled_mac() else home / "printer.cer",
            compile_template(spec)
        ),
        inspect_bambu,
        demo_bambu,
        "telemetry",
    ),
    "ipp": Driver(
        ("host",),
        lambda row, spec, home, lan: Photo(row, spec["options"]),
        inspect_ipp,
        lambda row, spec: dict(identity=True, ipp=True),
        "ipp",
    ),
    "udp-status": Driver(
        ("host",),
        lambda row, spec, home, lan: CNC(row, spec["options"], lan),
        inspect_broadcast,
        lambda row, spec: dict(broadcast=True),
        "broadcast",
    ),
    "http-json": Driver(
        ("host", "port", "path"),
        lambda row, spec, home, lan: JsonDevice(row, lan, spec),
        inspect_json,
        demo_json,
        "fields",
    ),
}


def bind(device, key, definition):
    if hasattr(device, "configure"):
        device.configure(definition)
    device.info = device.info | public_info(key, definition)


def adapter(row, definition, home, lan, interface=None):
    profile = compile_template(definition)
    if row["model"] != profile.model:
        raise ValueError("Device profile mismatch")
    device = DRIVERS[profile.driver].create(row, definition, home, lan)
    if isinstance(device, CNC):
        device.interface = interface
    bind(device, row["templateId"], definition)
    return device
