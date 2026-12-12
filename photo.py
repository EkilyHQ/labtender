"""Read-only IPP status and job monitoring for the Princiao Smart 2 Pro."""

import hashlib
import ipaddress
import plistlib
import os
import re
import subprocess
import threading
import time
from xml.parsers.expat import ExpatError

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


# Use plist output: plain text and some ipptool JSON versions merge job groups.
_JOB_TEST = """
{
OPERATION Get-Jobs
GROUP operation-attributes-tag
ATTR charset attributes-charset utf-8
ATTR language attributes-natural-language en
ATTR uri printer-uri $uri
ATTR keyword which-jobs SELECTOR
ATTR keyword requested-attributes job-id,job-uuid,job-name,job-state,document-format,document-format-supplied,time-at-creation,time-at-completed,job-printer-up-time
STATUS successful-ok
STATUS successful-ok-ignored-or-substituted-attributes
}
"""
_STATES = {3: "QUEUED", 4: "HELD", 5: "RUNNING", 6: "PAUSE",
           7: "CANCELLED", 8: "FAILED", 9: "FINISH"}


def photo_job(raw, stamp):
    uid = raw.get("job-uuid")
    if not uid and isinstance(raw.get("job-id"), int):
        uid = f"{raw['job-id']}/{raw.get('time-at-creation')}"
    state = raw.get("job-state")
    if not isinstance(uid, str) or not uid or state not in _STATES:
        raise ValueError("Invalid job")
    uptime = raw.get("job-printer-up-time")

    def timestamp(key):
        n = raw.get(key)
        if isinstance(n, int) and isinstance(uptime, int) and 0 < n <= uptime:
            return stamp - (uptime - n)
        return None

    name = raw.get("job-name")
    fmt = raw.get("document-format-supplied") or raw.get("document-format")
    return dict(
        identity=hashlib.sha256(uid.encode()).hexdigest(),
        task=name.strip()[:256] if isinstance(name, str) else "",
        format=fmt[:100] if isinstance(fmt, str) else "",
        first=timestamp("time-at-creation"),
        ended=timestamp("time-at-completed") if state >= 7 else None,
        state=_STATES[state], open=state < 7,
    )


def query_jobs(host):
    script = "".join(_JOB_TEST.replace("SELECTOR", key)
                     for key in ("not-completed", "completed"))
    response = subprocess.run(
        ["/usr/bin/ipptool", "-T", "4", "-X",
         f"ipp://{host}:631/ipp/print", "/dev/stdin"],
        input=script.encode(), capture_output=True, timeout=7, check=True,
    )
    # ipptool appends a human-readable summary after multi-test plists.
    document, end, _ = response.stdout.partition(b"</plist>")
    report = plistlib.loads(document + end)
    if (not report["Successful"] or len(report["Tests"]) != 2
            or not all(test["ResponseAttributes"] for test in report["Tests"])):
        raise ValueError("Incomplete job response")
    stamp = time.time()
    jobs = {}
    for test in report["Tests"]:
        for raw in test["ResponseAttributes"]:
            if "job-id" in raw or "job-state" in raw:
                job = photo_job(raw, stamp)
                # The printer may finish a job between the two queries.
                jobs[job["identity"]] = job
    return list(jobs.values())


class Photo:
    def __init__(self, row):
        self.info = dict(id=row["id"], name=row["name"], model=MODEL, kind="photo")
        self.host = ipaddress.IPv4Address(row["host"])
        self.ending = threading.Event()
        self.worker = threading.Thread(target=self.poll, daemon=True)
        self.latest = (None, None)
        self.lock = threading.Lock()
        self.pending_jobs = None

    def drain_jobs(self):
        with self.lock:
            event, self.pending_jobs = self.pending_jobs, None
        return event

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
                values = parse(result.stdout)
                if self.ending.is_set():
                    break
                try:
                    jobs = query_jobs(self.host)
                except (OSError, subprocess.SubprocessError, ValueError, KeyError,
                        TypeError, AttributeError, OverflowError, ExpatError, plistlib.InvalidFileException):
                    # A job query failure must not mark the whole printer offline
                    # or turn an incomplete response into an empty queue.
                    values["jobsError"] = True
                else:
                    stamp = time.time()
                    with self.lock:
                        self.pending_jobs = dict(
                            device=self.info["id"], printer=self.info["name"],
                            first=stamp, photoJobs=jobs,
                        )
                    live = [j for j in jobs if j["open"]]
                    values["photoJobs"] = [
                        {k: j[k] for k in ("task", "format", "state")} for j in live
                    ]
                self.latest = (time.time(), values)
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
