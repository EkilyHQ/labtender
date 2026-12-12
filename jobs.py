"""Read only the current job over the authenticated printer's own file service."""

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
from xml.etree import ElementTree as ET

from device_templates import runtime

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


class Connection:
    def __init__(self, printer):
        self.host = printer.host
        self.serial = printer.client.serial
        chain = printer.client.chain
        self.leaf = chain[0]
        self.ctx = ssl.create_default_context(cafile=str(printer.ca))
        self.ctx.verify_flags = printer.client.context.verify_flags
        self.ctx.load_verify_locations(
            cadata="".join(ssl.DER_cert_to_PEM_cert(c) for c in chain[1:])
        )
        self.until = time.monotonic() + 60

    def check(self):
        if time.monotonic() > self.until:
            raise TimeoutError

    def wrap(self, raw, session=None):
        tls = self.ctx.wrap_socket(raw, server_hostname=self.serial, session=session)
        if tls.getpeercert(True) != self.leaf:
            tls.close()
            raise ssl.SSLError("Unexpected certificate")
        return tls

    def open(self, port):
        return self.wrap(socket.create_connection((self.host, port), timeout=8))


# Implicit FTPS. The data channel reuses the control session.
class Files(ftplib.FTP_TLS):
    def ntransfercmd(self, cmd, rest=None):
        raw, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.conn.wrap(raw, self.sock.session), size


def external(conn, code, name):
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
        buf = io.BytesIO()
        with ftp.transfercmd("RETR /" + name) as channel:
            while chunk := channel.recv(65536):
                conn.check()
                if buf.tell() + len(chunk) > LIMIT:
                    raise ValueError("Archive too large")
                buf.write(chunk)
        ftp.voidresp()
        return buf
    finally:
        ftp.close()


class Internal:
    """X2D local file browser. Only model listing and downloads are supported."""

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

    def send(self, body, channel=2):
        if channel == 2:
            body = json.dumps(body, separators=(",", ":")).encode()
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

    def download(self, name):
        path = "/userdata/model/history/" + name
        size = None
        for page, _ in self.request(
            1, notify="DETAIL", type="model", storage="internal", api_version=2
        ):
            for item in page["file_lists"]:
                if item["name"] == name and item["path"] == path:
                    size = int(item["size"])
        if not size or not 0 < size <= LIMIT:
            raise ValueError("Missing or oversized job")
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


def fetch(printer, task, plate):
    name = filename(task)
    conn = Connection(printer)
    protocol = runtime(printer).files
    if protocol == "ftps":
        buf = external(conn, printer.code, name)
    elif protocol == "internal":
        with conn.open(6000) as sock:
            client = Internal(conn, sock)
            client.login(printer.code)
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
            seconds=int(fields.get("prediction") or 0) or None,
            grams=float(fields.get("weight") or 0) or None,
            filaments=[
                dict(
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
            self.info = dict(
                filename=name,
                plate=plate,
                sha256=digest,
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


class CurrentJob:
    """One in-memory job per printer. A stale worker never replaces a newer job."""

    def __init__(self):
        self.saved_token = None
        self.saving = None
        self.save_retry = 0
        self.identity = None
        self.token = None
        self.inflight = None
        self.archive = None
        self.path_data = None
        self.retry_at = 0

    def observe(self, printer, row):
        key = None
        if (
            row["online"]
            and row["state"] in {"PREPARE", "RUNNING", "PAUSE"}
            and row.get("task")
        ):
            with printer.lock:
                file = printer.data.get("gcode_file") or ""
                generation = printer.job_generation
                if row["task"] != (printer.data.get("subtask_name") or file):
                    return
            match = (
                re.search(r"(?:^|/)plate_(\d{1,4})\.gcode$", file)
                if isinstance(file, str)
                else None
            )
            if isinstance(row["task"], str):
                key = (row["task"], int(match[1]) if match else None, generation)
        if key != self.identity:
            self.save_retry = 0
            self.identity = key
            self.token = secrets.token_hex(12) if key else None
            self.archive = self.path_data = None
            self.retry_at = 0
        if self.token:
            row["jobId"] = self.token

    def preserve(self, printer, history):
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
                data = await asyncio.to_thread(self.archive.paths)
                if self.current(printer, key):
                    self.path_data = data
            else:
                obj = await asyncio.to_thread(fetch, printer, *self.identity[:2])
                if self.current(printer, key):
                    self.archive = obj
        except Exception as exc:
            if key == self.token:
                logging.getLogger("uvicorn.error").warning(
                    "Printer preview %s: %s", printer.model, type(exc).__name__
                )
                self.retry_at = time.monotonic() + 30
