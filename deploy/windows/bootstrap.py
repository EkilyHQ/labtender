"""Fixed, elevated maintenance actions invoked only by the Windows installer."""
import json
import os
from pathlib import Path
import secrets
import release_update
import socket
import subprocess
import sys
from urllib.request import build_opener, ProxyHandler

import pywintypes
import win32service as scm
import win32serviceutil as services

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parent
APP = BASE / "app"
DATA = BASE / "data"
SERVICE = "Labtender"
READER = "LabtenderNetwork"
UPDATER = "LabtenderUpdater"
NETWORK = BASE / "network"
EXE = APP / "python.exe"
SERVICES = {
    SERVICE: ("service.py", r"NT AUTHORITY\LocalService", SERVICE),
    READER: ("tailnet.py", "LocalSystem", "Labtender Network"),
    UPDATER: ("updater.py", "LocalSystem", "Labtender Update"),
}


def binary(name):
    return f'"{EXE}" -I -B -X utf8 "{APP / SERVICES[name][0]}"'


RULES = {
    "Labtender - Tailscale": ("protocol=TCP", "localport=8080", "profile=any",
                             "localip=100.64.0.0/10", "remoteip=100.64.0.0/10"),
    "Labtender - Direct HTTPS": ("protocol=TCP", "localport=18742", "profile=private",
                                  "remoteip=LocalSubnet"),
    "Labtender - Direct discovery": ("protocol=UDP", "localport=18742", "profile=private",
                                      "remoteip=LocalSubnet"),
    "Labtender - LAN discovery": ("protocol=UDP", "localport=1990,2021,3333,5353", "profile=private",
                            "remoteip=LocalSubnet"),
}


def run(exe, *args, check=True):
    subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32" / (exe + ".exe")), *args],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=30, check=check)


def firewall(install):
    for name, rules in RULES.items():
        flags = ["name=" + name, "program=" + str(EXE), "dir=in"]
        run("netsh", "advfirewall", "firewall", "delete", "rule", *flags, check=False)
        if install:
            run("netsh", "advfirewall", "firewall", "add", "rule", *flags,
                "action=allow", "enable=yes", *rules)


def installed(name):
    manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
    try:
        try:
            service = scm.OpenService(manager, name, scm.SERVICE_QUERY_CONFIG)
        except pywintypes.error as exc:
            if exc.winerror == 1060:
                return False
            raise
        try:
            cfg = scm.QueryServiceConfig(service)
            if cfg[3].lower() != binary(name).lower() or cfg[7].lower() != SERVICES[name][1].lower():
                raise RuntimeError("Service name already used")
            return True
        finally:
            scm.CloseServiceHandle(service)
    finally:
        scm.CloseServiceHandle(manager)


def stop(name):
    state = services.QueryServiceStatus(name)[1]
    if state != scm.SERVICE_STOPPED:
        if state != scm.SERVICE_STOP_PENDING:
            services.StopService(name)
        services.WaitForServiceStatus(name, scm.SERVICE_STOPPED, 45)


def preflight():
    # Verify all native imports and ownership before touching existing services.
    os.environ["LABTENDER_DEMO"] = "1"
    import zeroconf
    import ipp_client
    subprocess.run([str(ROOT / "ffmpeg.exe"), "-version"], check=True, timeout=8,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import service
    import tailnet
    import updater
    import serve
    if (serve.app.version != (ROOT / "VERSION").read_text()
            or service.ROOT != ROOT or tailnet.ROOT != ROOT or updater.ROOT != ROOT):
        raise ValueError("Unexpected application version")
    active = [name for name in SERVICES if installed(name)]
    if SERVICE not in active:
        with socket.socket() as main, socket.socket() as admin:
            for sock, addr in [(main, ("0.0.0.0", 8080)), (admin, ("127.0.0.1", 8081))]:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind(addr)
    lease = os.environ.get("LABTENDER_UPGRADE_LEASE")
    if lease and not {SERVICE, UPDATER}.issubset(active):
        raise ValueError("Missing updater service")
    if SERVICE in active and services.QueryServiceStatus(SERVICE)[1] != scm.SERVICE_STOPPED:
        if UPDATER in active:
            if not release_update.before_stop((ROOT / "VERSION").read_text(), lease or "manual"):
                raise RuntimeError("Update deferred, printer or transfer busy")
        else:
            # Initial overlay of a pre-updater host. It has no approval API.
            # Verify the visible device state as well as the installer's user notice.
            from software_update import device_block
            http = build_opener(ProxyHandler({}))
            with http.open("http://127.0.0.1:8080/api/v1/devices", timeout=8) as response:
                if device_block(json.load(response)):
                    raise RuntimeError("Wait for idle printers before first upgrade")
    elif lease:
        raise ValueError("Dashboard unavailable")
    try:
        for name in active:
            stop(name)
    except Exception:
        for name in active:
            if services.QueryServiceStatus(name)[1] == scm.SERVICE_STOPPED:
                services.StartService(name)
        raise


def protect(folder, rights):
    folder.mkdir(exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("Unexpected service folder")
    run("icacls", str(folder), "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F",
        "*S-1-5-32-544:(OI)(CI)F", r"NT SERVICE\Labtender:(OI)(CI)" + rights)


def install():
    created = []
    try:
        for name, (_, user, title) in SERVICES.items():
            if not installed(name):
                run("sc", "create", name, "binPath=", binary(name), "start=", "auto",
                    "obj=", user, "DisplayName=", title)
                created.append(name)
            run("sc", "failure", name, "reset=", "86400", "actions=", "restart/10000/restart/30000/none/0")
        run("sc", "sidtype", SERVICE, "unrestricted")
        protect(DATA, "M")
        protect(NETWORK, "RX")
        # Writable only by SYSTEM and administrators. Never use a path or
        # executable supplied by the LocalService dashboard.
        (NETWORK / release_update.KEY).write_text(json.dumps(secrets.token_hex(32)), encoding="ascii")
        firewall(True)
        for name in (READER, SERVICE):
            services.StartService(name)
            services.WaitForServiceStatus(name, scm.SERVICE_RUNNING, 60)
        version = (APP / "VERSION").read_text()
        http = build_opener(ProxyHandler({}))
        with http.open("http://127.0.0.1:8080/healthz", timeout=8) as response:
            result = json.load(response)
            if result.get("status") != "ok" or result.get("version") != version:
                raise RuntimeError("Dashboard version mismatch")
        with http.open("http://127.0.0.1:8080/", timeout=8) as response:
            if b"/assets/" not in response.read(128 * 1024):
                raise RuntimeError("Dashboard UI unavailable")
        with http.open("http://127.0.0.1:8081/manage/software", timeout=8) as response:
            state = json.load(response)
            if state.get("current") != version or state.get("supported") is not True:
                raise RuntimeError("Update service unavailable")
        services.StartService(UPDATER)
        services.WaitForServiceStatus(UPDATER, scm.SERVICE_RUNNING, 30)
    except Exception:
        for name in SERVICES:
            if installed(name):
                stop(name)
        for name in created:
            run("sc", "delete", name)
        if SERVICE in created:
            firewall(False)
        raise


def uninstall():
    active = [name for name in SERVICES if installed(name)]
    for name in active:
        stop(name)
    for name in active:
        run("sc", "delete", name)
    firewall(False)


if __name__ == "__main__":
    os.chdir(ROOT)
    try:
        {"prepare": preflight, "install": install, "remove": uninstall}[sys.argv[1]]()
    except Exception as exc:
        # Show a useful stage in the installer without printing device credentials.
        print(f"{sys.argv[1]}: {type(exc).__name__} ({getattr(exc, 'winerror', '')})", flush=True)
        raise
