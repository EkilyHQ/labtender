"""IPP status and job monitoring with template-pinned identity."""

import hashlib
import windows_host
import ipaddress
import plistlib
import os
import re
import subprocess
import threading
import time
import uuid
from xml.parsers.expat import ExpatError

from device_templates import BUILTINS
from telemetry import fresh_sample

DEFAULT = BUILTINS["princiao-smart-2-pro"]
MODEL = DEFAULT["model"]


def printer_uuid(value):
    """Canonicalize the IPP URI and DNS-SD TXT forms without accepting placeholders."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower().removeprefix("urn:uuid:")
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{32}", value):
        return None
    key = uuid.UUID(value)
    return str(key) if key.int not in (0, 2**128 - 1) else None


def parse(output, model=MODEL, options=None):
    options = options or DEFAULT["options"]
    fields = output if isinstance(output, dict) else dict(re.findall(r"^\s*([\w-]+) \([^)]*\) = ([^\r\n]*)", output, re.M))
    ident = fields.get("printer-device-id", "")
    attrs = dict(item.split(":", 1) for item in ident.split(";") if ":" in item)
    if attrs.get("MFG") != options["manufacturer"] or attrs.get("MDL") != model:
        raise ValueError("Device model mismatch")
    level = fields.get("marker-levels", "")
    ribbon = (
        int(level)
        if options["ribbon"]
        and fields.get("marker-types") == "ink-ribbon"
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


def cups_jobs(host):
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
    return [test["ResponseAttributes"] for test in report["Tests"]]


def query_jobs(host):
    if os.name == "nt" or windows_host.bundled_mac():
        import ipp_client
        groups = [ipp_client.jobs(host, key) for key in ("not-completed", "completed")]
    else:
        groups = cups_jobs(host)
    stamp = time.time()
    jobs = {}
    for rows in groups:
        for raw in rows:
            if "job-id" in raw or "job-state" in raw:
                job = photo_job(raw, stamp)
                # The printer may finish a job between the two queries.
                jobs[job["identity"]] = job
    return list(jobs.values())


class Photo:
    def __init__(self, row, options=None):
        self.options = options or DEFAULT["options"]
        self.info = dict(
            id=row["id"], name=row["name"], model=row.get("model", MODEL), kind="photo"
        )
        self.host = ipaddress.IPv4Address(row["host"])
        self.ipp_uuid = printer_uuid(row.get("ipp_uuid"))
        if "ipp_uuid" in row and not self.ipp_uuid:
            raise ValueError("Invalid saved printer UUID")
        self.ending = threading.Event()
        self.worker = threading.Thread(target=self.poll, daemon=True)
        self.latest = (None, None)
        self.updated_tick = None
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

    def cups_status(self):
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
        return result.stdout

    def read_status(self):
        if os.name == "nt" or windows_host.bundled_mac():
            import ipp_client
            fields = ipp_client.status(self.host)
        else:
            fields = self.cups_status()
        values = parse(fields, self.info["model"], self.options)
        # Check the pinned identity on every poll, even at the old IP.
        # Never request a different unit's job history after a DHCP change.
        ids = [fields.get("printer-uuid")] if isinstance(fields, dict) else re.findall(r"^\s*printer-uuid \(uri\) = ([^\r\n]*)", fields, re.M)
        uid = printer_uuid(ids[0]) if len(ids) == 1 else None
        if self.ipp_uuid and self.ipp_uuid != uid:
            raise ValueError("Printer UUID mismatch")
        return values, uid, fields

    def poll(self):
        while not self.ending.is_set():
            try:
                values, uid, _ = self.read_status()
                # A slow job query must not renew the earlier status reading.
                updated, tick = time.time(), time.monotonic()
                if self.ending.is_set():
                    break
                if self.options["jobs"]:
                    try:
                        jobs = query_jobs(self.host)
                    except (
                        OSError,
                        subprocess.SubprocessError,
                        ValueError,
                        KeyError,
                        TypeError,
                        AttributeError,
                        OverflowError,
                        ExpatError,
                        plistlib.InvalidFileException,
                    ):
                        # A job query failure must not mark the whole printer offline
                        # or turn an incomplete response into an empty queue.
                        values["jobsError"] = True
                    else:
                        stamp = time.time()
                        with self.lock:
                            self.pending_jobs = dict(
                                device=self.info["id"],
                                printer=self.info["name"],
                                first=stamp,
                                photoJobs=jobs,
                            )
                        live = [j for j in jobs if j["open"]]
                        values["photoJobs"] = [
                            {k: j[k] for k in ("task", "format", "state")} for j in live
                        ]
                with self.lock:
                    self.ipp_uuid = uid
                    self.latest, self.updated_tick = (updated, values), tick
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                with self.lock:
                    self.latest, self.updated_tick = (self.latest[0], None), None
            self.ending.wait(self.options["interval"])

    def snapshot(self):
        with self.lock:
            (stamp, values), tick = self.latest, self.updated_tick
        fresh = bool(values and fresh_sample(stamp, tick, 2 * self.options["interval"] + 10))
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
