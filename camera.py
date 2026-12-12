"""On-demand, in-memory Bambu streams. Never pass secrets to shell commands."""

import asyncio
import socket
import ssl
import struct
import time
import subprocess
from device_templates import profile_for_model
from stream import video_frames, decode
from contextlib import closing, suppress


def frames(printer):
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
        (printer.host, 322 if profile_for_model(printer.model).stream == "fmp4" else 6000), timeout=5
    ) as raw:
        with ctx.wrap_socket(raw, server_hostname=client.serial) as cam:
            if cam.getpeercert(True) != chain[0]:
                raise ssl.SSLError("Camera identity mismatch")
            if profile_for_model(printer.model).stream == "fmp4":
                yield from video_frames(cam, printer)
                return
            cam.sendall(
                struct.pack(
                    "<4I32s32s", 64, 0x3000, 0, 0, b"bblp", printer.code.encode("ascii")
                )
            )
            yield from jpeg_frames(cam)


def jpeg_frames(cam):
    data = bytearray()
    deadline = time.monotonic() + 12
    while len(data) < 4000000 and time.monotonic() < deadline:
        block = cam.recv(65536)
        if not block:
            break
        data.extend(block)
        while True:
            start = data.find(b"\xff\xd8\xff")
            if start < 0:
                break
            end = data.find(b"\xff\xd9", start)
            if end < 0:
                break
            yield bytes(data[start : end + 2]), True
            del data[: end + 2]
            deadline = time.monotonic() + 12
    raise OSError("Incomplete JPEG")


def read_frame(printer):
    with closing(frames(printer)) as source:
        data, _ = next(source)
        return decode(data) if profile_for_model(printer.model).stream == "fmp4" else data


async def fragmented(source, camera):
    # Remux only. The printer URL and credentials never reach FFmpeg.
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-loglevel",
        "error",
        "-probesize",
        "32768",
        "-analyzeduration",
        "0",
        "-f",
        "h264",
        "-r",
        "30",
        "-i",
        "pipe:0",
        "-c:v",
        "copy",
        "-movflags",
        "+empty_moov+default_base_moof+frag_keyframe",
        "-frag_duration",
        "160000",
        "-flush_packets",
        "1",
        "-f",
        "mp4",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    async def feed():
        try:
            while True:
                data, key = await asyncio.to_thread(next, source, None) or (None, False)
                if not data:
                    break
                if key:
                    camera.key = data
                proc.stdin.write(data)
                await proc.stdin.drain()
        finally:
            proc.stdin.close()

    task = asyncio.create_task(feed())
    try:
        chunk = bytearray()
        while True:
            header = await proc.stdout.readexactly(8)
            size = int.from_bytes(header[:4], "big")
            if not 8 <= size <= 8000000 - len(chunk):
                raise ValueError
            chunk.extend(header)
            chunk.extend(await proc.stdout.readexactly(size - 8))
            if header[4:] in (b"moov", b"mdat"):
                yield bytes(chunk), header[4:] == b"moov"
                chunk.clear()
    finally:
        task.cancel()
        with suppress(ProcessLookupError):
            proc.kill()
        await asyncio.gather(task, return_exceptions=True)
        await proc.communicate()


class Camera:
    def __init__(self, printer):
        self.printer = printer
        self.lock = asyncio.Lock()
        self.frame = None
        self.timestamp = None
        self.attempt = 0
        self.expiry = None
        self.available = None
        self.viewers = set()
        self.worker = None
        self.init = self.key = None

    def publish(self, chunk):
        for queue in list(self.viewers):
            if queue.full():
                self.viewers.remove(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(chunk)

    async def produce(self):
        source = frames(self.printer)
        try:
            if profile_for_model(self.printer.model).stream == "fmp4":
                async for chunk, init in fragmented(source, self):
                    if init:
                        self.init = chunk
                    self.available = True
                    self.publish(chunk)
            else:
                while True:
                    frame, _ = await asyncio.to_thread(next, source)
                    self.available = True
                    self.frame, self.timestamp = frame, time.time()
                    self.publish(
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(frame)).encode()
                        + b"\r\n\r\n"
                        + frame
                        + b"\r\n"
                    )
        except (OSError, ValueError, asyncio.IncompleteReadError):
            self.available = False
        finally:
            with suppress(ValueError):
                source.close()
            self.publish(None)
            self.init = self.key = self.frame = None
            self.worker = None

    async def live(self, valid):
        queue = asyncio.Queue(maxsize=10)
        self.viewers.add(queue)
        if self.init:
            queue.put_nowait(self.init)
        if not self.worker:
            self.worker = asyncio.create_task(self.produce())
        try:
            while valid():
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    break
                if not data or not valid():
                    break
                yield data
        finally:
            self.viewers.discard(queue)
            if not self.viewers and self.worker:
                self.worker.cancel()
                await asyncio.gather(self.worker, return_exceptions=True)

    async def get(self, manual=False):
        queued = time.monotonic()
        async with self.lock:
            if self.attempt < queued and time.monotonic() - self.attempt >= (
                1 if manual else 4
            ):
                self.attempt = time.monotonic()
                try:
                    if self.key:
                        self.frame = await asyncio.to_thread(decode, self.key)
                    elif not (self.worker and self.frame):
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
