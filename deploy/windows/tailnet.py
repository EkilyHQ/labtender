"""Read only the local Tailscale status for the Windows collector.

The Tailscale app can be owned by an interactive session. Its Windows local
API permits SYSTEM while that session is active. Keep this service separate
from HTTP, printers and the writable application data. No requests or paths
come from the collector, the network, or a user profile.
"""
import json
import os
from pathlib import Path
import subprocess
import threading

ROOT = Path(__file__).resolve().parent
CACHE = ROOT.parent / "network" / "status.json"


def unpack(raw):
    data = json.loads(raw)
    state = data.get("BackendState")
    if state != "Running":
        return {"BackendState": state if state in ("NeedsLogin", "Stopped", "Starting", "NeedsMachineAuth") else "Unavailable"}

    def entry(row):
        return {k: row[k] for k in ("ID", "UserID", "Online", "HostName", "TailscaleIPs") if k in row}

    # Do not save login URLs, contact details, endpoints, public keys or routes.
    peers = (entry(p) for p in (data.get("Peer") or {}).values() if p.get("Online"))
    return {"BackendState": state, "Self": entry(data["Self"]),
            "Peer": {str(i): p for i, p in enumerate(peers)}}


def status():
    exe = Path(os.environ["ProgramFiles"]) / "Tailscale" / "tailscale.exe"
    if not exe.is_file() or exe.resolve() != exe:
        return {}
    raw = subprocess.check_output(
        [str(exe), "status", "--json"], cwd=exe.parent, stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return unpack(raw)


def refresh(stopped):
    previous = None
    try:
        while not stopped.is_set():
            try:
                value = status()
            except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError):
                value = {"BackendState": "Unavailable"}
            try:
                if value == previous and CACHE.exists():
                    os.utime(CACHE)
                else:
                    temp = CACHE.with_suffix(".tmp")
                    temp.write_bytes(json.dumps(value, separators=(",", ":")).encode())
                    temp.replace(CACHE)
                    previous = value
            except OSError:
                # A reader might still have it open. Stale entries expire.
                previous = None
            stopped.wait(6)
    finally:
        CACHE.unlink(missing_ok=True)
        CACHE.with_suffix(".tmp").unlink(missing_ok=True)


if __name__ == "__main__":
    import servicemanager
    import win32service as scm
    from win32serviceutil import ServiceFramework

    class Network(ServiceFramework):
        _svc_name_ = "LabtenderNetwork"
        _svc_display_name_ = "Labtender Network"
        stopped = threading.Event()

        def SvcStop(self):
            self.ReportServiceStatus(scm.SERVICE_STOP_PENDING, waitHint=12000)
            self.stopped.set()

        SvcShutdown = SvcStop

        def SvcDoRun(self):
            refresh(self.stopped)

    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(Network)
    servicemanager.StartServiceCtrlDispatcher()
