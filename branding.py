"""Branding is shared across viewers. Only a fixed-size raster reaches the dashboard."""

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
    return dict(name=name, logo=logo, revision=uuid.uuid4().hex)
