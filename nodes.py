"""Local studio identity and read-only node projections."""

import json
import os
import platform
import re
import socket
import uuid
from pathlib import Path


def initialize(path, persist):
    if path and path.exists():
        row = json.loads(path.read_bytes())
        for k in ("studioId", "locationId", "nodeId", "revision"):
            uuid.UUID(row[k])
        return row
    row = {
        k: uuid.uuid4().hex for k in ("studioId", "locationId", "nodeId", "revision")
    }
    row.update(locationName="本地工作室", name="节点 01")
    if path:
        persist(path, row)
    return row


def rename(row, data):
    values = {}
    for field in ("locationName", "name"):
        value = data.get(field)
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value.strip()) > 40
            or not value.strip().isprintable()
        ):
            raise ValueError
        values[field] = value.strip()
    return row | values | dict(revision=uuid.uuid4().hex)


def hardware(demo):
    if demo:
        return dict(
            model="Raspberry Pi 3 Model B",
            os="Raspberry Pi OS",
            arch="aarch64",
            cores=4,
        )
    try:
        model = Path("/proc/device-tree/model").read_text().rstrip("\0\n")
    except OSError:
        model = None
    try:
        system = platform.freedesktop_os_release()["PRETTY_NAME"]
    except (OSError, KeyError):
        system = platform.system() or None
    if system == "Darwin":
        system = "macOS " + platform.mac_ver()[0]
        import subprocess
        try:
            model = subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "hw.model"], text=True, timeout=2,
            ).strip()[:80] or None
        except (OSError, subprocess.SubprocessError):
            pass
    if os.name == "nt":
        release, build, _, _ = platform.win32_ver()
        system = ("Windows " + release).strip() + (f" ({build})" if build else "")
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                # Many PCs report only an opaque part number as ProductName.
                # Use the family too, without disclosing the serial or UUID.
                parts = []
                for field in ("SystemFamily", "SystemProductName"):
                    try:
                        raw = winreg.QueryValueEx(key, field)[0]
                    except OSError:
                        continue
                    value = " ".join(raw.split()) if isinstance(raw, str) else ""
                    if (value.isprintable() and value.lower() not in {
                        "", "default string", "system product name", "to be filled by o.e.m.", "unknown"
                    } and value not in parts):
                        parts.append(value)
                model = " · ".join(parts)[:160] or None
        except (ImportError, OSError):
            pass
    return dict(
        model=model, os=system, arch=platform.machine() or None, cores=os.cpu_count()
    )


def source(row):
    return {key: row[key] for key in ("nodeId", "locationId", "studioId")}


def describe(
    row,
    config,
    sample,
    hardware,
    version,
    addresses,
    tail_state,
    *,
    demo,
    private,
    online,
    port=8080,
):
    devices = sample["devices"]
    enabled = len(devices)
    total = enabled if demo else len(config["devices"])
    connected = sum(bool(d["online"]) for d in devices)
    counts = dict(
        configured=total,
        online=connected,
        offline=enabled - connected,
        disabled=max(0, total - enabled),
        issues=sum(
            bool(d["errors"])
            or d["state"] in ("FAILED", "STOPPED")
            or d.get("accepting") is False
            for d in devices
            if d["online"]
        ),
    )
    node = source(row) | dict(
        name=row["name"],
        locationName=row["locationName"],
        studioName=config.get("branding", {}).get("name", "Labtender"),
        local=True,
        role="standalone",
        online=online,
        updated=sample["timestamp"],
        version=version,
        hardware=hardware,
        system=sample["system"],
        devices=counts,
        tailscale=tail_state,
    )
    if private:
        node["revision"] = row["revision"]
        node["network"] = dict(
            hostname="lab-node" if demo else socket.gethostname(),
            lan=(
                ["192.0.2.10"]
                if demo
                else [
                    ip
                    for ip, iface in addresses.items()
                    if iface == config.get("interface") and iface != "tailscale0"
                ]
            ),
            tailscale=(
                ["100.64.0.10"]
                if demo
                else [ip for ip, iface in addresses.items() if iface == "tailscale0"]
            ),
        )
        name = node["network"]["hostname"].lower().removesuffix(".local")
        hostname = f"{name}.local"
        if (not demo and node["network"]["lan"] and hostname in config.get("hosts", [])
                and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name)):
            node["network"]["dashboardUrl"] = f"http://{hostname}:{port}/"
    return node
