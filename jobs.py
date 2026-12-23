"""Authenticated slice transfers, history previews and current job observation."""

import asyncio
import secrets
import logging
import gzip
import ftplib
import hashlib
import io
import itertools
import json
import re
import socket
import ssl
import struct
import time
import zipfile
import zlib
from contextlib import contextmanager
from xml.etree import ElementTree as ET

from device_templates import runtime
from path_cache import VERSION as PATH_VERSION

LIMIT = 24 * 1024**2


def filename(task):
    if (
        not isinstance(task, str)
        or not task.strip()
        or len(task) > 220
        or not task.isprintable()
        or any(c in task for c in "/\\#")
        or task in (".", "..")
    ):
        raise ValueError("Invalid task name")
    return task if task.lower().endswith(".3mf") else task + ".gcode.3mf"


class TransferDeadline(TimeoutError):
    """The caller's absolute deadline expired while the connection was still active."""


class TransferError(ValueError):
    """A local failure before publish. Never pass a device's raw reply to the UI."""

    def __init__(self, stage, reason):
        super().__init__(stage, reason)
        self.stage, self.reason = stage, reason


@contextmanager
def transfer_stage(stage):
    try:
        yield
    except TransferError:
        raise
    except Exception as exc:
        if isinstance(exc, TransferDeadline):
            reason = "expired"
        elif isinstance(exc, TimeoutError):
            reason = "timeout"
        elif isinstance(exc, ssl.SSLError):
            reason = "tls"
        elif isinstance(exc, ftplib.error_perm):
            reason = "refused"
        else:
            reason = "failed"
        raise TransferError(stage, reason) from None


class Connection:
    def __init__(self, printer, *, deadline=None):
        self.host = printer.host
        self.serial = printer.client.serial
        chain = printer.client.chain
        self.leaf = chain[0]
        self.ctx = ssl.create_default_context(cafile=str(printer.ca))
        self.ctx.verify_flags = printer.client.context.verify_flags
        if len(chain) > 1:
            self.ctx.load_verify_locations(
                cadata="".join(ssl.DER_cert_to_PEM_cert(c) for c in chain[1:])
            )
        # Ordinary preview reads have a 60 s limit. A confirmed dispatch shares
        # the original, non-renewable bed check deadline across both directions.
        self.until = time.monotonic() + 60 if deadline is None else deadline

    def check(self):
        if time.monotonic() >= self.until:
            raise TransferDeadline

    def wrap(self, raw, session=None):
        tls = self.ctx.wrap_socket(raw, server_hostname=self.serial, session=session)
        if tls.getpeercert(True) != self.leaf:
            tls.close()
            raise ssl.SSLError("Unexpected certificate")
        return tls

    def open(self, port):
        self.check()
        return self.wrap(socket.create_connection((self.host, port), timeout=8))


# Implicit FTPS. The data channel reuses the control session.
class Files(ftplib.FTP_TLS):
    def ntransfercmd(self, cmd, rest=None):
        raw, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.conn.wrap(raw, self.sock.session), size


@contextmanager
def external_session(conn, code):
    ftp = Files(context=conn.ctx, timeout=8)
    ftp.conn = conn
    ftp.host = conn.host
    ftp.sock = conn.open(990)
    try:
        ftp.af = ftp.sock.family
        ftp.file = ftp.sock.makefile("r", encoding="utf-8")
        ftp.welcome = ftp.getresp()
        ftp.login("bblp", code)
        ftp.prot_p()
        ftp.voidcmd("TYPE I")
        yield ftp
    finally:
        ftp.close()


def external(conn, code, name):
    with external_session(conn, code) as ftp:
        buf = io.BytesIO()
        with ftp.transfercmd("RETR /" + name) as channel:
            while chunk := channel.recv(65536):
                conn.check()
                if buf.tell() + len(chunk) > LIMIT:
                    raise ValueError("Archive too large")
                buf.write(chunk)
        ftp.voidresp()
        return buf


def copy_name(obj):
    digest = obj.info["sha256"]
    stem = obj.info["filename"].removesuffix(".gcode.3mf")
    stem = re.sub(r"[^a-zA-Z0-9_-]", "_", re.sub(r"(?:-R[a-f0-9]{12})?-[a-fA-F0-9]{8}$", "", stem))
    return f"{stem[:40] or 'Print'}-R{secrets.token_hex(6)}-{digest[:8]}.gcode.3mf"


def verify_copy(conn, copy, digest):
    conn.check()
    if hashlib.sha256(copy.getbuffer()).hexdigest() != digest:
        raise TransferError("verify", "mismatch")
    conn.check()


def upload_copy(printer, obj, *, deadline=None):
    """Write a new card file only, then verify all bytes via the pinned FTPS service."""
    name = copy_name(obj)
    with transfer_stage("upload"):
        conn = Connection(printer, deadline=deadline)
        with obj.buf.getbuffer() as data:
            if not 0 < len(data) <= LIMIT:
                raise ValueError
            with external_session(conn, printer.code) as ftp:
                conn.check()
                with ftp.transfercmd("STOR /" + name) as channel:
                    for offset in range(0, len(data), 65536):
                        conn.check()
                        channel.sendall(data[offset:offset + 65536])
                ftp.voidresp()
    with transfer_stage("readback"):
        conn.check()
        verify_copy(conn, external(conn, printer.code, name), obj.info["sha256"])
    return name


def upload_internal(printer, obj, *, deadline=None, archive_name=None):
    """Never overwrite an existing archive. Verify even a reused copy in full."""
    name = archive_name or copy_name(obj)
    with transfer_stage("upload"):
        conn = Connection(printer, deadline=deadline)
        with conn.open(6000) as sock:
            client = Internal(conn, sock)
            client.login(printer.code)
            if archive_name is None or name not in client.listing():
                with obj.buf.getbuffer() as content:
                    client.upload(name, content)
            with transfer_stage("readback"):
                conn.check()
                verify_copy(conn, client.download(name), obj.info["sha256"])
    return name


class Internal:
    """X2D authenticated file transfer."""

    def __init__(self, conn, sock):
        self.conn = conn
        self.sock = sock
        self.seq = itertools.count(1)

    def read(self, n):
        buf = bytearray()
        while len(buf) < n:
            self.conn.check()
            part = self.sock.recv(n - len(buf))
            if not part:
                raise EOFError
            buf.extend(part)
        return bytes(buf)

    def send(self, body, channel=2, *, chunk=None):
        if channel == 2:
            body = json.dumps(body, separators=(",", ":")).encode()
        if chunk is not None:
            body += b"\n\n" + bytes(chunk)
        self.sock.sendall(
            struct.pack(
                "<4I", len(body), 0x0100013F + (channel << 16), next(self.seq), 0
            )
        )
        self.sock.sendall(body)

    def receive(self, channel=2):
        n, magic, _, _ = struct.unpack("<4I", self.read(16))
        # X2D varies the high byte on data frames; validate the channel and signature.
        if n > 4 * 1024**2 or (magic & 0x00FFFFFF) != (channel << 16) + 0x013F:
            raise ValueError("Bad frame")
        return self.read(n)

    def login(self, code):
        self.send(struct.pack("8s8s", b"bblp", code.encode()), 1)
        if self.receive(1) != bytes(4):
            raise ValueError("Login rejected")
        self.send(
            dict(
                sequence=0,
                mtype=12291,
                req=dict(t_av=1, mtype=12289, peer_t=3, pid="labtender", ver="0.5.0"),
            )
        )
        if json.loads(self.receive())["result"] != 0:
            raise ValueError("Setup rejected")

    def request(self, cmd, **params):
        if cmd not in (1, 4):
            raise ValueError
        key = next(self.seq)
        self.send(dict(mtype=12289, cmdtype=cmd, sequence=key, req=params))
        for _ in range(2048):
            header, _, chunk = self.receive().partition(b"\n\n")
            obj = json.loads(header)
            if (
                obj["sequence"] != key
                or obj["cmdtype"] != cmd
                or obj["result"] not in (0, 1)
            ):
                raise ValueError("Read failed")
            yield obj["reply"], chunk
            if obj["result"] == 0:
                return
        raise ValueError("Incomplete response")

    def upload(self, name, data):
        if not 0 < len(data) <= LIMIT or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}\.gcode\.3mf", name):
            raise ValueError("Invalid model")
        key = next(self.seq)

        def response(cmd, result):
            frame = json.loads(self.receive())
            if (frame["sequence"] != key or frame["cmdtype"] != cmd
                    or frame["result"] != result):
                raise ValueError("Storage refused request")
            return frame.get("reply")

        self.send(dict(mtype=12289, cmdtype=7, sequence=key,
                       req=dict(api_version=3, peer="studio", peer_t=3)))
        caps = response(7, 0)
        if "emmc" not in caps["upload_storage"] or caps["allow_internal_model_download"] is not True:
            raise ValueError("Cannot verify uploads")
        key = next(self.seq)
        header = dict(mtype=12289, cmdtype=5, sequence=key)
        self.send(dict(header, req=dict(type="model", storage="emmc", path=name, total=len(data))))
        # Result 19 would overwrite an existing file. Only accept a new session.
        reply = response(5, 1)
        kib = reply["chunk_size"]
        if reply["offset"] != 0 or type(kib) is not int or not 1 <= kib <= 1024:
            raise ValueError("Invalid transfer window")
        size = kib * 1024
        # One request sequence and one final reply for the entire chunk stream.
        for i, offset in enumerate(range(0, len(data), size)):
            self.conn.check()
            chunk = data[offset:offset + size]
            req = dict(frag_id=i, offset=offset, size=len(chunk))
            if offset + len(chunk) == len(data):
                req["file_md5"] = hashlib.md5(data, usedforsecurity=False).hexdigest()
            self.send(dict(header, req=req), chunk=chunk)
        response(5, 0)

    def listing(self):
        files = {}
        for page, _ in self.request(
            1, notify="DETAIL", type="model", storage="internal", api_version=2
        ):
            for item in page["file_lists"]:
                name = item["name"]
                if item["path"] != "/userdata/model/history/" + name:
                    continue
                if name.lower().endswith(".3mf"):
                    if name in files:
                        raise ValueError("Duplicate history path")
                    files[name] = int(item["size"])
        return files

    def download(self, name, files=None):
        if filename(name) != name:
            raise ValueError("Invalid history filename")
        size = (self.listing() if files is None else files).get(name, 0)
        if not 0 < size <= LIMIT:
            raise ValueError("Missing or oversized job")
        path = "/userdata/model/history/" + name
        buf = io.BytesIO()
        for reply, chunk in self.request(4, path=path, offset=0):
            if (
                reply.get("offset", buf.tell()) != buf.tell()
                or buf.tell() + len(chunk) > size
            ):
                raise ValueError("Fragment mismatch")
            buf.write(chunk)
        if buf.tell() != size:
            raise ValueError("Incomplete file")
        return buf

    def resolve_local(self, task, plate, layers, model, files):
        # A title is not a file identifier. Never choose the newest/first variant,
        # or infer uniqueness from a partial directory scan.
        if (not plate or not layers or len(files) > 64
                or any(not 0 < size <= LIMIT for size in files.values())
                or sum(files.values()) > 64 * 1024**2):
            raise ValueError("Incomplete local history")
        match = None
        for name in files:
            buf = self.download(name, files)
            if not matches_local(buf, task, plate, layers, model):
                continue
            obj = Archive(buf, name, plate)
            if match and match.info["sha256"] != obj.info["sha256"]:
                raise ValueError("Ambiguous local print")
            match = obj
        if not match or self.listing() != files:
            raise ValueError("Local history missing or changed")
        match.local_match = (task, layers)
        return match


def matches_local(buf, task, plate, layers, model):
    with zipfile.ZipFile(buf) as z:
        if len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("Duplicate archive member")
        raw = member(z, "3D/3dmodel.model", 4 * 1024**2)
        if b"<!" in raw or b"\x00" in raw:
            raise ValueError("Invalid model XML")
        titles = [m.text for m in ET.fromstring(raw).findall("{*}metadata")
                  if m.get("name") == "Title"]
        if titles != [task]:
            return False
        path = f"Metadata/plate_{plate}.gcode"
        if path not in z.namelist():
            return False
        project = json.loads(member(z, "Metadata/project_settings.config", 2 * 1024**2))
        if project["printer_model"].removeprefix("Bambu Lab ") != model.removeprefix("Bambu Lab "):
            return False
        with z.open(path) as stream:
            header = stream.read(8192)
        count = re.search(rb"(?m)^; total layer number: (\d+)[ \t]*\r?$", header)
        if not count:
            raise ValueError("Missing layer count")
        if int(count[1]) != layers:
            return False
        checksum = member(z, path + ".md5", 128).decode("ascii").strip().lower()
        if hashlib.md5(member(z, path, 32 * 1024**2), usedforsecurity=False).hexdigest() != checksum:
            raise ValueError("Invalid plate checksum")
        return True


def fetch(printer, task, plate, local_layers=None):
    name = filename(task)
    conn = Connection(printer)
    protocol = runtime(printer).files
    if protocol == "ftps":
        buf = external(conn, printer.code, name)
    elif protocol == "internal":
        with conn.open(6000) as sock:
            client = Internal(conn, sock)
            client.login(printer.code)
            if local_layers:
                files = client.listing()
                if name not in files:
                    return client.resolve_local(task, plate, local_layers, runtime(printer).model, files)
                buf = client.download(name, files)
            else:
                buf = client.download(name)
    else:
        raise ValueError
    return Archive(buf, name, plate)


def member(z, name, limit):
    info = z.getinfo(name)
    if info.file_size > limit:
        raise ValueError("Member too large")
    return z.read(info)


def png(z, key):
    try:
        b = member(z, key, 2 * 1024**2)
        if b.startswith(b"\x89PNG\r\n\x1a\n") and all(
            0 < x <= 2048 for x in struct.unpack(">II", b[16:24])
        ):
            return b
    except (KeyError, ValueError, struct.error, zipfile.BadZipFile):
        pass
    return None


def plate_preview(z):
    """Rectangular slicer coordinates for display only. Never infer a bed from the part."""
    details = {}
    try:
        project = json.loads(member(z, "Metadata/project_settings.config", 2 * 1024**2))
        for key, field in [("curr_bed_type", "bedType"), ("printer_model", "printerModel")]:
            value = project.get(key)
            if isinstance(value, str) and 0 < len(value) <= 64 and value.isprintable():
                details[field] = value
        area = project.get("printable_area")
        if not isinstance(area, list) or len(area) != 4:
            return details
        points = []
        for value in area:
            if not isinstance(value, str) or not re.fullmatch(r"-?\d{1,4}(?:\.\d{1,6})?x-?\d{1,4}(?:\.\d{1,6})?", value):
                return details
            points.append(tuple(map(float, value.split("x"))))
        xs, ys = zip(*points)
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        if (10 <= x1 - x0 <= 1000 and 10 <= y1 - y0 <= 1000
                and set(points) == {(x, y) for x in (x0, x1) for y in (y0, y1)}):
            details["bedBounds"] = [x0, y0, x1, y1]
    except (LookupError, AttributeError, ValueError, RuntimeError, OSError, EOFError,
            zipfile.BadZipFile, zlib.error):
        pass
    return details


def metadata(z, plate):
    raw = member(z, "Metadata/slice_info.config", 524288)
    if b"<!" in raw:
        raise ValueError
    plates = ET.fromstring(raw).findall(".//plate")
    for element in plates:
        fields = {e.get("key"): e.get("value") for e in element.findall("metadata")}
        if str(plate) != fields.get("index", str(plate) if len(plates) == 1 else ""):
            continue
        return dict(
            pauseTimes={int(n): int(t) for p in element.findall("pause_list/pause")
                        if re.fullmatch(r"[1-9][0-9]{0,6}", n := p.get("layer", ""))
                        and re.fullmatch(r"[0-9]{1,6}", t := p.get("time", ""))},
            pauseLayers=sorted({
                int(layer) for pause in element.findall("pause_list/pause")
                if re.fullmatch(r"[0-9]{1,7}", layer := pause.get("layer", "")) and int(layer) > 0
            }),
            seconds=int(fields.get("prediction") or 0) or None,
            grams=float(fields.get("weight") or 0) or None,
            filaments=[
                dict(
                    id=int(e.get("id")) if re.fullmatch(r"[1-9]\d?", e.get("id", "")) else None,
                    type=e.get("type", "")[:32],
                    grams=float(e.get("used_g") or 0),
                    color=(e.get("color") if re.fullmatch(
                        r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", e.get("color", "")
                    ) else None),
                )
                for e in element.findall("filament")[:16]
            ],
        )
    return {}


class Archive:
    local_match = None
    upload_info = None

    def __init__(self, buf, name, plate):
        self.buf = buf
        digest = hashlib.sha256(buf.getbuffer()).hexdigest()
        suffix = re.search(r"-([0-9a-f]{8})\.gcode\.3mf$", name, re.I)
        if suffix and not digest.startswith(suffix[1].lower()):
            raise ValueError("Task digest mismatch")
        with zipfile.ZipFile(buf) as z:
            plates = [
                int(m[1])
                for n in z.namelist()
                if (m := re.fullmatch(r"Metadata/plate_(\d+)\.gcode", n))
            ]
            if plate is None and len(plates) == 1:
                plate = plates[0]
            if plate not in plates:
                raise ValueError("Ambiguous plate")
            self.path = f"Metadata/plate_{plate}.gcode"
            self.cover = png(z, f"Metadata/plate_{plate}.png") or png(
                z, f"Metadata/plate_no_light_{plate}.png"
            )
            self.top = png(z, f"Metadata/top_{plate}.png")
            # A missing thumbnail must not discard a usable slice.
            try:
                details = metadata(z, plate)
                json.dumps(details, allow_nan=False)
            except (
                KeyError,
                ET.ParseError,
                ValueError,
                OverflowError,
                zipfile.BadZipFile,
            ):
                details = {}
            details.update(plate_preview(z))
            self.info = dict(
                filename=name,
                plate=plate,
                sha256=digest,
                pathVersion=PATH_VERSION,
                size=buf.getbuffer().nbytes,
                cover=bool(self.cover),
                top=bool(self.top),
                paths=z.getinfo(self.path).file_size <= 32 * 1024**2,
                **details,
            )

    def paths(self):
        """Strip comments, setup, secrets and non-motion commands before delivery."""
        if not self.info["paths"]:
            raise ValueError
        out = io.BytesIO()
        movement = re.compile(rb"G[0123](?:\s+[XYZEIFJR][-+.\d]+)+")
        with zipfile.ZipFile(self.buf) as z, z.open(self.path) as g, gzip.GzipFile(
            fileobj=out, mode="wb", compresslevel=2
        ) as stream, io.BufferedWriter(stream, 131072) as compressed:
            for line in g:
                if len(line) > 2048:
                    continue
                if line.startswith(b"; CHANGE_LAYER"):
                    compressed.write(b"L\n")
                elif line.startswith(b"; Z_HEIGHT:"):
                    value = float(line.split(b":", 1)[1])
                    compressed.write(f"Z{value}\n".encode())
                elif line.lstrip().startswith((b"T", b"M621 ")):
                    # Only expose a zero-based filament index, never tool commands.
                    match = re.match(rb"(?:T|M621\s+S)([0-9]{1,2})(?:A)?(?=[;\s]|$)", line.lstrip())
                    if match and int(match[1]) < 16:
                        compressed.write(b"F" + match[1] + b"\n")
                elif line.startswith((b"G", b"M8")):
                    cmd = line.partition(b";")[0].strip()
                    if cmd in (
                        b"M82",
                        b"M83",
                        b"G90",
                        b"G91",
                        b"G92 E0",
                    ) or movement.fullmatch(cmd):
                        compressed.write(cmd + b"\n")
        return out.getvalue()


def next_pause(info, row):
    # Studio stores minutes remaining at each planned pause (M73 R).
    layer = row.get("layer")
    if layer is None:
        return
    for n in info.get("pauseLayers", []):
        if n <= layer or (row.get("layers") and n > row["layers"]):
            continue
        remaining = row.get("minutes")
        at = info.get("pauseTimes", {}).get(n)
        minutes = remaining - at if remaining is not None and at is not None and remaining >= at else None
        return dict(layer=n, minutes=minutes)


class CurrentJob:
    """One in-memory job per printer. A stale worker never replaces a newer job."""

    def __init__(self):
        self.history = None
        self.saved_token = None
        self.saving = None
        self.save_retry = 0
        self.identity = None
        self.token = None
        self.inflight = None
        self.archive = None
        self.path_data = None
        self.retry_at = 0
        self.submitted = None

    def remember_upload(self, obj, name):
        # A unique, read-back-verified copy already exists on the collector.
        # Only use it if the printer actually reports this exact generated name.
        if not name.endswith("-" + obj.info["sha256"][:8] + ".gcode.3mf"):
            return
        obj.info["filename"] = name
        self.submitted = (time.monotonic() + 120, obj)

    def observe(self, printer, row):
        key = None
        if (
            row["online"]
            and row["state"] in {"PREPARE", "RUNNING", "PAUSE"}
            and not row.get("calibration")
            and row.get("task")
        ):
            with printer.lock:
                file = printer.data.get("gcode_file") or ""
                generation = printer.job_generation
                local = printer.data.get("print_type") == "local"
                index = str(printer.data.get("plate_idx"))
                if row["task"] != (printer.data.get("subtask_name") or file):
                    return
            match = (
                re.search(r"(?:^|/)plate_(\d{1,4})\.gcode$", file)
                if isinstance(file, str)
                else None
            )
            if isinstance(row["task"], str):
                plate = int(match[1]) if match else None
                if local and plate is None and re.fullmatch(r"[1-9][0-9]{0,3}", index):
                    plate = int(index)
                layers = row.get("layers") if local and plate else None
                key = (row["task"], plate, generation, layers)
        if key != self.identity:
            self.save_retry = 0
            self.identity = key
            self.token = secrets.token_hex(12) if key else None
            self.archive = self.path_data = None
            self.retry_at = 0
        if self.submitted:
            until, obj = self.submitted
            if time.monotonic() >= until:
                self.submitted = None
            elif key and key[0] in (obj.info["filename"], obj.info["filename"].removesuffix(".gcode.3mf")):
                if key[1] in (None, obj.info["plate"]):
                    self.archive = obj
                self.submitted = None
        if self.token:
            row["jobId"] = self.token
            if self.archive and row["state"] in ("PREPARE", "RUNNING"):
                pause = next_pause(self.archive.info, row)
                if pause:
                    row["nextPause"] = pause

    def preserve(self, printer, history):
        self.history = history
        if (not self.token or self.saved_token == self.token
                or time.monotonic() < max(self.retry_at, self.save_retry)
                or (self.saving and not self.saving.done())):
            return
        self.saving = asyncio.create_task(self._save(printer, history, self.token))

    async def _save(self, printer, history, token):
        try:
            if not self.current(printer, token):
                return
            device = printer.info["id"]
            target = await asyncio.to_thread(history.target, device, self.identity[0])
            if not target or not self.current(printer, token):
                return
            record, saved = target
            if not saved:
                obj = await self.load(printer, token)
                await asyncio.to_thread(history.attach, record, device, obj)
            self.saved_token = token
        except LookupError:
            return
        except Exception as exc:
            if self.token == token:
                self.save_retry = time.monotonic() + 30
                logging.getLogger("uvicorn.error").warning(
                    "Slice archive %s: %s", printer.model, type(exc).__name__
                )

    def current(self, printer, key):
        if not key or key != self.token:
            return False
        row = printer.snapshot()
        return (
            row["online"]
            and row["state"] in {"PREPARE", "RUNNING", "PAUSE"}
            and row["task"] == self.identity[0]
            and printer.job_generation == self.identity[2]
        )

    async def load(self, printer, key, paths=False):
        while self.current(printer, key):
            if self.archive and (not paths or self.path_data):
                return self.archive
            if time.monotonic() < self.retry_at:
                raise ValueError("Unavailable")
            if not self.inflight or self.inflight.done():
                self.inflight = asyncio.create_task(self._read(printer, key))
            await asyncio.shield(self.inflight)
        raise LookupError

    async def _read(self, printer, key):
        if not self.current(printer, key):
            return
        try:
            if self.archive:
                archive = self.archive
                if self.history is None:
                    data = await asyncio.to_thread(archive.paths)
                else:
                    data = await asyncio.to_thread(self.history.paths.read, archive)
                if self.current(printer, key):
                    self.path_data = data
            else:
                task, plate, _, layers = self.identity
                obj = None
                if self.history is not None:
                    with printer.lock:
                        data = printer.data.copy()
                    try:
                        obj = await asyncio.to_thread(
                            self.history.current_archive, printer.info["id"], data,
                            task, plate, printer.snapshot().get("layers"),
                        )
                    except Exception as exc:
                        logging.getLogger("uvicorn.error").warning(
                            "Preview archive unavailable: %s", type(exc).__name__
                        )
                if not self.current(printer, key):
                    return
                if obj is None:
                    obj = await asyncio.to_thread(fetch, printer, task, plate, layers)
                else:
                    logging.getLogger("uvicorn.error").info(
                        "Printer preview %s: restored from local archive", printer.model
                    )
                if self.current(printer, key):
                    self.archive = obj
        except Exception as exc:
            if key == self.token:
                logging.getLogger("uvicorn.error").warning(
                    "Printer preview %s: %s", printer.model, type(exc).__name__
                )
                self.retry_at = time.monotonic() + (180 if self.identity[3] else 30)
