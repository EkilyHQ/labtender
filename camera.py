"""On-demand, in-memory Bambu stills. Never pass secrets to shell commands."""

import asyncio
import socket
import ssl
import struct
import time
import subprocess
from stream import still


def read_frame(printer):
    client = printer.client
    # The camera can omit the intermediate CA sent by MQTT.
    ctx = ssl.create_default_context(cafile=str(printer.ca))
    chain = getattr(client, "chain", None)
    if not chain:
        raise OSError("No authenticated MQTT connection")
    ctx.verify_flags = client.context.verify_flags
    ctx.load_verify_locations(
        cadata="".join(ssl.DER_cert_to_PEM_cert(x) for x in chain[1:])
    )
    with socket.create_connection(
        (printer.host, 322 if printer.model == "X2D" else 6000), timeout=5
    ) as raw:
        with ctx.wrap_socket(raw, server_hostname=client.serial) as cam:
            if cam.getpeercert(True) != chain[0]:
                raise ssl.SSLError("Camera identity mismatch")
            if printer.model == "X2D":
                return still(cam, printer)
            cam.sendall(
                struct.pack(
                    "<4I32s32s", 64, 0x3000, 0, 0, b"bblp", printer.code.encode("ascii")
                )
            )
            data = bytearray()
            until = time.monotonic() + 7
            while len(data) < 4 * 1024 * 1024 and time.monotonic() < until:
                chunk = cam.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
                start = data.find(b"\xff\xd8\xff")
                if start >= 0:
                    end = data.find(b"\xff\xd9", start)
                    if end > start:
                        return bytes(data[start : end + 2])
    raise OSError("No frame")


class Camera:
    def __init__(self, printer):
        self.printer = printer
        self.lock = asyncio.Lock()
        self.frame = None
        self.timestamp = None
        self.attempt = 0
        self.expiry = None
        self.available = None

    async def get(self, manual=False):
        queued = time.monotonic()
        async with self.lock:
            if self.attempt < queued and time.monotonic() - self.attempt >= (
                1 if manual else 4
            ):
                self.attempt = time.monotonic()
                try:
                    self.frame = await asyncio.to_thread(read_frame, self.printer)
                    self.timestamp = time.time()
                    self.available = True
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.available = False
                    self.frame = None
                if self.expiry:
                    self.expiry.cancel()
                self.expiry = asyncio.get_running_loop().call_later(
                    15, setattr, self, "frame", None
                )
            if not self.frame:
                raise OSError("Camera unavailable")
            return self.frame, self.timestamp
