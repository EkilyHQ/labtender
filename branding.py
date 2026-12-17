"""Branding is shared across viewers. Only a fixed-size raster reaches the dashboard."""

import asyncio
import json
import re
from fastapi import HTTPException
import base64
import struct
import uuid
import zlib

SIZE = 128
DEFAULT = {"name": "Labtender", "logo": None, "revision": "default"}


def png_chunk(tag, data):
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data))
    )


def encode_logo(pixels):
    # The browser rasterizes the selected file to an RGBA square.
    size = SIZE * SIZE * 4
    if not isinstance(pixels, str) or len(pixels) != ((size + 2) // 3) * 4:
        raise ValueError
    raw = base64.b64decode(pixels, validate=True)
    if len(raw) != size:
        raise ValueError
    stride = SIZE * 4
    rows = b"".join(b"\0" + raw[i : i + stride] for i in range(0, size, stride))
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"IDAT", zlib.compress(rows))
        + png_chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def changed(old, data):
    name = data["name"].strip()
    if not name or len(name) > 32 or not name.isprintable():
        raise ValueError
    logo = old["logo"]
    if "pixels" in data:
        logo = None if data["pixels"] is None else encode_logo(data["pixels"])
    return dict(name=name, logo=logo, revision=uuid.uuid4().hex, clock=max(0, stamp(old)[0]) + 1)


def stamp(value):
    """Old customized dashboards outrank untouched or reset legacy defaults."""
    if not isinstance(value, dict):
        return (-1, "")
    clock = value.get("clock", 0)
    rev = value.get("revision")
    if (type(clock) is not int or not 0 <= clock < 2**53 or not isinstance(rev, str)
            or not re.fullmatch("[0-9a-f]{32}", rev)
            or (not clock and value.get("name") == DEFAULT["name"] and not value.get("logo"))):
        return (-1, "")
    return clock, rev


def checked_logo(logo):
    if logo is None:
        return None
    prefix = "data:image/png;base64,"
    if not isinstance(logo, str) or not logo.startswith(prefix):
        raise ValueError
    png = base64.b64decode(logo[len(prefix):], validate=True)
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)
    data = png[41:-16]
    if png != (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header)
               + png_chunk(b"IDAT", data) + png_chunk(b"IEND", b"")):
        raise ValueError
    decoder = zlib.decompressobj()
    stride = SIZE * 4 + 1
    rows = decoder.decompress(data, SIZE * stride + 1)
    if (not decoder.eof or decoder.unused_data or len(rows) != SIZE * stride
            or any(rows[::stride])):
        raise ValueError
    return logo


class Sync:
    def __init__(self, config, home, lock, persist):
        self.config, self.path = config, home / "config.json"
        self.lock, self.persist = lock, persist

    def version(self):
        return stamp(self.config.get("branding"))

    async def receive(self, room, pk, version):
        if not isinstance(version, list) or len(version) != 2 or self.lock.locked():
            return
        target = stamp(dict(clock=version[0], revision=version[1]))
        if target <= self.version():
            return
        try:
            async with asyncio.timeout(3):
                raw = await room.file_request(pk, "/manage/branding", 96000)
            value = json.loads(raw)
            if stamp(value) != target or not isinstance(value.get("name"), str):
                return
            new = dict(name=changed(DEFAULT, {"name": value["name"]})["name"],
                       logo=checked_logo(value["logo"]), revision=target[1], clock=target[0])
            # No await between file_request's final trust check and lock acquisition.
            if self.lock.locked() or target <= self.version():
                return
            async with self.lock:
                self.persist(self.path, self.config | {"branding": new})
                self.config["branding"] = new
        except (HTTPException, ValueError, KeyError, TypeError, OSError, RecursionError, zlib.error):
            # Retry on the next advertisement without dropping printer telemetry.
            return
