"""Temporary binary handoff. MCP arguments never contain local paths or file bodies."""

import asyncio
import hashlib
import io
import secrets
import warnings
from dataclasses import dataclass
from urllib.parse import unquote

from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response

from .api import JobError, device_path

MAX_BYTES = 24 * 1024**2
PAPER = {"na_index-4x6_4x6in": (1200, 1800), "oe_photo_3x3in": (900, 900)}


@dataclass(frozen=True)
class Upload:
    device: str
    name: str
    content: bytes
    digest: str

    @property
    def kind(self):
        return "3d" if self.name.lower().endswith(".3mf") else "photo"


class Uploads:
    """At most two binary transfers, one per session. Serialize expensive decodes."""

    def __init__(self):
        self.preflight = asyncio.Lock()
        self.pending = {}

    def drop(self, owner, key=None):
        item = self.pending.get(owner)
        if item and (key is None or item[0] == key):
            del self.pending[owner]

    def claim(self, owner, key, device):
        item = self.pending.get(owner)
        if not item or item[0] != key or not item[1] or item[1].device != device:
            raise JobError("上传已过期、已使用或属于其他设备或客户端，请重新选择文件")
        del self.pending[owner]
        return item[1]

    async def receive(self, owner, request):
        headers = request.headers
        if owner.mode == "read":
            return Response(status_code=403)
        if headers.get("content-type") != "application/octet-stream":
            return Response(status_code=415)
        if len(self.pending) >= 2 or owner in self.pending:
            return Response(status_code=409)
        device = headers.get("x-labtender-device", "")
        try:
            device_path(device)
            name = unquote(headers.get("x-labtender-filename", ""), errors="strict")
            size = int(headers["content-length"])
        except (KeyError, ValueError):
            return Response(status_code=400)
        if (
            not name.isprintable()
            or len(name) > 220
            or "/" in name
            or "\\" in name
            or not name.lower().endswith((".3mf", ".jpeg", ".jpg", ".png", ".webp"))
        ):
            return Response(status_code=400)
        if not 0 < size <= MAX_BYTES:
            return Response(status_code=413)
        key = secrets.token_urlsafe(24)
        self.pending[owner] = (key, None)
        try:
            data = bytearray()
            digest = hashlib.sha256()
            async with asyncio.timeout(60):
                async for chunk in request.stream():
                    if len(data) + len(chunk) > size:
                        return Response(status_code=413)
                    digest.update(chunk)
                    data.extend(chunk)
            if len(data) != size or digest.hexdigest() != headers.get("x-labtender-sha256"):
                return Response(status_code=400)
            if owner not in self.pending:
                return Response(status_code=404)
            self.pending[owner] = (key, Upload(device, name, bytes(data), digest.hexdigest()))
            asyncio.get_running_loop().call_later(60, self.drop, owner, key)
            return JSONResponse({"upload_id": key})
        except (ClientDisconnect, TimeoutError):
            return Response(status_code=408)
        finally:
            if self.pending.get(owner) == (key, None):
                self.drop(owner)


def render_photo(data: bytes, media: str, fit: str) -> bytes:
    if media not in PAPER or fit not in ("contain", "cover"):
        raise JobError("请核对照片机当前相纸和排版方式")
    from PIL import Image, ImageOps

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as source:
                if source.width * source.height > 64_000_000 or getattr(source, "is_animated", False):
                    raise JobError("请使用 6400 万像素以内的单张静态照片")
                # Shrink big camera images before orientation/RGBA copies.
                # A single 64 MP RGBA buffer already occupies ~244 MiB.
                if min(source.size) > 2400:
                    ratio = 2400 / min(source.size)
                    source.thumbnail(tuple(round(x * ratio) for x in source.size))
                ImageOps.exif_transpose(source, in_place=True)
                if source.width > source.height and PAPER[media][0] != PAPER[media][1]:
                    source = source.transpose(Image.Transpose.ROTATE_270)
                w, h = PAPER[media]
                resize = ImageOps.fit if fit == "cover" else ImageOps.contain
                img = resize(source, (w, h), method=Image.Resampling.LANCZOS).convert("RGBA")
            photo = Image.new("RGB", (w, h), "white")
            photo.paste(img, ((w - img.width) // 2, (h - img.height) // 2), img)
            out = io.BytesIO()
            photo.save(out, "JPEG", quality=96, dpi=(300, 300))
            return out.getvalue()
    except JobError:
        raise
    except (
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise JobError("无法解析照片，请检查格式和分辨率") from None
