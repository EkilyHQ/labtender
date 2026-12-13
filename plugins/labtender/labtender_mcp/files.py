"""Bound local inputs and render one photo to the dashboard's print contract."""

import io
import os
import stat
import warnings
import zipfile
from hashlib import sha256
from pathlib import Path

from .client import JobError

MAX_BYTES = 24 * 1024**2
PAPER = {"na_index-4x6_4x6in": (1200, 1800), "oe_photo_3x3in": (900, 900)}


def allowed_root(value: str) -> Path:
    try:
        folder = Path(value).expanduser().resolve(strict=True)
        if folder.is_dir() and folder != Path(folder.anchor) and folder != Path.home():
            return folder
    except (OSError, ValueError, RuntimeError):
        pass
    raise JobError("请用 --root 指定已存在的专用文件夹，不能开放整个磁盘或用户目录")


def read_file(value: str, roots: tuple[Path, ...], kind: str) -> tuple[str, bytes, str]:
    try:
        path = Path(value).expanduser()
        if not path.is_absolute() or ".." in path.parts or not roots:
            raise JobError("请提供 --root 允许目录内的绝对文件路径")
        # Require the actual path, including parents, to be below a configured root.
        # Walk from a directory descriptor to also reject swapped symlinks on POSIX.
        parent = next((r for r in roots if path.is_relative_to(r)), None)
        if not parent or path.resolve(strict=True) != path:
            raise JobError("请选择允许目录中的普通文件，不可使用符号链接")
        suffixes = {".jpg", ".jpeg", ".png", ".webp"} if kind == "photo" else {".3mf"}
        if path.suffix.lower() not in suffixes or not path.name.isprintable() or len(path.name) > 220:
            raise JobError("照片支持 JPEG、PNG、WebP。3D 打印需要已切片的 3MF")
        if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in path.relative_to(parent).parts[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                source = os.fdopen(
                    os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd), "rb"
                )
            finally:
                os.close(fd)
        else:
            source = path.open("rb")
        with source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
                raise JobError("文件须为 24 MiB 以内的非空普通文件")
            data = source.read(MAX_BYTES + 1)
            if len(data) != info.st_size:
                raise JobError("文件大小已变化，请重新选择")
        if kind == "3d" and not (data.startswith(b"PK\x03\x04") and zipfile.is_zipfile(io.BytesIO(data))):
            raise JobError("请选择有效的已切片 3MF 文件")
        return path.name, data, sha256(data).hexdigest()
    except JobError:
        raise
    except (OSError, ValueError, RuntimeError):
        raise JobError("无法读取指定文件，请确认路径和目录权限") from None


def render_photo(data: bytes, media: str, fit: str) -> bytes:
    if media not in PAPER or fit not in ("contain", "cover"):
        raise JobError("请核对照片机当前相纸和排版方式")
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise JobError("当前 Python 缺少图像组件，照片请通过看板发送") from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as source:
                if source.width * source.height > 64_000_000 or getattr(source, "is_animated", False):
                    raise JobError("请使用 6400 万像素以内的单张静态照片")
                img = ImageOps.exif_transpose(source).convert("RGBA")
            w, h = PAPER[media]
            if w != h and img.width > img.height:
                img = img.transpose(Image.Transpose.ROTATE_270)
            size = (w, h)
            photo = Image.new("RGB", size, "white")
            resize = ImageOps.fit if fit == "cover" else ImageOps.contain
            img = resize(img, size, method=Image.Resampling.LANCZOS)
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
