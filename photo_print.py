"""One confirmed, pre-rendered photo per IPP request. Never replay a lost reply."""
import os
import windows_host
import plistlib
import re
import struct
import subprocess
import tempfile
from xml.parsers.expat import ExpatError

from fastapi import HTTPException

from new_jobs import Document

LIMIT = 8 * 1024**2
PAPER = {"na_index-4x6_4x6in": (1200, 1800), "oe_photo_3x3in": (900, 900)}
IPP_ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError,
              IndexError, AttributeError, OverflowError, ExpatError, plistlib.InvalidFileException)
# The only interpolated attribute is a keyword in PAPER. No submitted filenames or
# other user strings enter the ipptool program or process arguments.
_JOB = """
{{
OPERATION {operation}
GROUP operation-attributes-tag
ATTR charset attributes-charset utf-8
ATTR language attributes-natural-language en
ATTR uri printer-uri $uri
ATTR name job-name "照片"
ATTR mimeMediaType document-format image/jpeg
ATTR boolean ipp-attribute-fidelity true
GROUP job-attributes-tag
ATTR integer copies 1
ATTR keyword media {media}
ATTR keyword print-scaling fit
{file}
STATUS successful-ok
}}
"""


def check_jpeg(data, size):
    """Only a single baseline canvas JPEG, already oriented for the active paper."""
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError
    pos, frame = 2, False
    seen = set()
    for _ in range(64):
        marker, code, length = struct.unpack_from(">BBH", data, pos)
        end = pos + 2 + length
        if marker != 255 or length < 2 or end > len(data) - 2:
            raise ValueError
        if code == 0xC0:
            depth, h, w, components = struct.unpack_from(">BHHB", data, pos + 4)
            if frame or length != 17 or depth != 8 or components != 3 or (w, h) != size:
                raise ValueError
            frame = True
        elif code == 0xDA:
            if (not frame or length != 12 or not {0xDB, 0xC4} <= seen or end + 2 >= len(data)
                    or re.search(rb"\xff[^\x00\xd0-\xd7]", data[end:-2])):
                raise ValueError
            return
        elif code not in (0xDB, 0xC4, 0xDD) and not 0xE0 <= code <= 0xEF:
            raise ValueError
        seen.add(code)
        pos = end
    raise ValueError


def ipp(host, media, path=None):
    if media not in PAPER:
        raise ValueError
    if os.name == "nt" or windows_host.bundled_mac():
        import ipp_client
        return ipp_client.photo(host, media, path)
    args = ["/usr/bin/ipptool", "-T", "12", "-X", "-L"]
    if path:
        args += ["-f", path]
    args += [f"ipp://{host}:631/ipp/print", "/dev/stdin"]
    script = _JOB.format(operation="Print-Job" if path else "Validate-Job", media=media,
                         file="FILE $filename" if path else "")
    res = subprocess.run(args, input=script.encode(), capture_output=True, timeout=25)
    document, end, _ = res.stdout.partition(b"</plist>")
    report = plistlib.loads(document + end)
    test, = report["Tests"]
    if res.returncode or not report["Successful"] or test["StatusCode"] != "successful-ok":
        raise ValueError
    return test["ResponseAttributes"]


def preflight(p, media, identity):
    try:
        values, uid, output = p.read_status()
        if not uid or identity != (p.host, uid, p.info["name"]) or p.ipp_uuid != uid:
            raise HTTPException(409, "照片打印机身份或地址已变化，请重新连接并检查")
        formats = (None, output.get("document-format-supported", "")) if isinstance(output, dict) else re.search(r"^\s*document-format-supported \([^)]*\) = ([^\r\n]+)", output, re.M)
        if not formats or "image/jpeg" not in [v.strip() for v in formats[1].split(",")]:
            raise HTTPException(409, "此打印机不支持 JPEG 照片打印")
        if values["media"] != media:
            raise HTTPException(409, "相纸规格已变化，请重新选择照片")
        if (not values["accepting"] or values["state"] not in ("IDLE", "RUNNING")
                or values["errors"] or values["ribbon"] == 0):
            raise HTTPException(409, "打印机暂不能接收照片，请检查相纸、色带和设备状态")
        ipp(p.host, media)
    except IPP_ERRORS:
        raise HTTPException(409, "无法确认照片打印机和打印参数，请检查设备后重试") from None


def prepare(p, data, media):
    if media not in PAPER:
        raise HTTPException(400, "请装入支持的 4 × 6 或 3 × 3 英寸相纸")
    try:
        check_jpeg(data, PAPER[media])
    except (ValueError, struct.error):
        raise HTTPException(400, "照片格式或尺寸与相纸不符，请重新选择图片") from None
    identity = (p.host, p.ipp_uuid, p.info["name"])
    preflight(p, media, identity)
    return Document(p, data, "photo.jpg", media=media, identity=identity)


def start(doc):
    preflight(doc.printer, doc.media, doc.identity)
    return submit(doc)


def submit(doc):
    """Single Print-Job after preflight, with no retry on an unknown response."""
    submitted = False
    try:
        if os.name == "nt" or windows_host.bundled_mac():
            submitted = True
            groups = ipp(doc.identity[0], doc.media, doc.data)
        else:
            with tempfile.NamedTemporaryFile(suffix=".jpg") as f:
                f.write(doc.data)
                f.flush()
                submitted = True
                groups = ipp(doc.identity[0], doc.media, f.name)
        job_id, = [g["job-id"] for g in groups if "job-id" in g]
        if type(job_id) is int and job_id > 0:
            return dict(status="accepted", job=job_id)
    except IPP_ERRORS:
        if not submitted:
            raise HTTPException(503, "无法准备照片文件，未发送打印") from None
    return dict(status="uncertain")
