"""Read-only IPP Get-Printer-Attributes for the Princiao Smart 2 Pro."""

import ipaddress
import os
import re
import subprocess
import threading
import time

MODEL = "Smart 2 Pro"


def parse(output):
    fields = dict(re.findall(r"^\s*([\w-]+) \([^)]*\) = ([^\r\n]*)", output, re.M))
    ident = fields.get("printer-device-id", "")
    if "MFG:Princiao;" not in ident or "MDL:Smart 2 Pro;" not in ident:
        raise ValueError("Device model mismatch")
    level = fields.get("marker-levels", "")
    ribbon = (
        int(level)
        if fields.get("marker-types") == "ink-ribbon"
        and level.isdigit()
        and int(level) <= 100
        else None
    )
    count = fields.get("queued-job-count", "")
    reasons = [
        s.strip()
        for s in fields.get("printer-state-reasons", "").split(",")
        if s.strip() not in ("", "none")
    ]
    return dict(
        state={"idle": "IDLE", "processing": "RUNNING", "stopped": "STOPPED"}.get(
            fields["printer-state"], "UNKNOWN"
        ),
        message=fields.get("printer-state-message"),
        errors=reasons,
        accepting={"true": True, "false": False}.get(
            fields.get("printer-is-accepting-jobs")
        ),
        queue=int(count) if count.isdigit() else None,
        ribbon=ribbon,
        media=fields.get("media-ready"),
        resolution=fields.get("printer-resolution-default"),
    )


class Photo:
    def __init__(self, row):
        self.info = dict(id=row["id"], name=row["name"], model=MODEL, kind="photo")
        self.host = ipaddress.IPv4Address(row["host"])
        self.ending = threading.Event()
        self.worker = threading.Thread(target=self.poll, daemon=True)
        self.latest = (None, None)

    def start(self):
        self.worker.start()

    def stop(self):
        self.ending.set()
        self.worker.join(timeout=8)

    def poll(self):
        while not self.ending.is_set():
            try:
                result = subprocess.run(
                    [
                        "/usr/bin/ipptool",
                        "-T",
                        "5",
                        "-tv",
                        f"ipp://{self.host}:631/ipp/print",
                        "/usr/share/cups/ipptool/get-printer-attributes.test",
                    ],
                    capture_output=True,
                    timeout=7,
                    check=True,
                    encoding="utf8",
                    errors="replace",
                    env={**os.environ, "LC_ALL": "C"},
                )
                self.latest = (time.time(), parse(result.stdout))
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                self.latest = (self.latest[0], None)
            self.ending.wait(15)

    def snapshot(self):
        stamp, values = self.latest
        fresh = bool(values and time.time() - stamp < 40)
        return (
            self.info
            | dict(
                updated=stamp,
                online=fresh,
                connection="live" if fresh else "offline",
                state="UNKNOWN",
                errors=[],
            )
            | (values if fresh else {})
        )


def adapter(row, ca):
    from printers import Printer
    from cnc import CNC, CNC_MODEL

    if row.get("model") == CNC_MODEL:
        return CNC(row)
    return Photo(row) if row.get("model") == MODEL else Printer(row, ca)
