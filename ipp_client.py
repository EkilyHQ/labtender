"""Bounded Windows IPP/1.1 client for the same fixed operations as the CUPS driver.

RFC 8010 / 8011. No service URL, redirect, retry, or untrusted file path. Only a
previously validated local IPv4 address and the driver's fixed /ipp/print endpoint.
"""
import http.client
import ipaddress
import secrets
import struct
from contextlib import closing


PRINTER = (
    "printer-state", "printer-state-message", "printer-state-reasons", "printer-device-id",
    "printer-is-accepting-jobs", "marker-types", "marker-levels", "queued-job-count",
    "printer-uuid", "media-ready", "printer-resolution-default", "document-format-supported",
)
JOBS = (
    "job-id", "job-uuid", "job-name", "job-state", "document-format",
    "document-format-supplied", "time-at-creation", "time-at-completed", "job-printer-up-time",
)
MAX_REPLY = 2 * 1024 * 1024


def attr(tag, name, values):
    result = bytearray()
    for value in values if isinstance(values, tuple) else (values,):
        raw = value.encode("utf-8") if isinstance(value, str) else value
        result.extend(struct.pack(">BH", tag, len(name)))
        result.extend(name.encode("ascii"))
        result.extend(struct.pack(">H", len(raw)))
        result.extend(raw)
        name = ""  # Additional values repeat the tag with a zero-length name.
    return bytes(result)


def value(tag, data):
    if tag in (0x21, 0x23) and len(data) == 4:
        return int.from_bytes(data, "big", signed=True)
    if tag == 0x22 and data in (b"\0", b"\1"):
        return "true" if data == b"\1" else "false"
    if tag == 0x32 and len(data) == 9:
        x, y, unit = struct.unpack(">iiB", data)
        return (str(x) if x == y else f"{x}x{y}") + {3:"dpi", 4:"dpcm"}[unit]
    if tag in (0x35, 0x36) and len(data) >= 4:
        offset = 2 + int.from_bytes(data[:2], "big")
        if len(data) == offset + 2 + int.from_bytes(data[offset:offset+2], "big"):
            return data[offset + 2:].decode("utf-8", "replace")
    if tag in (0x30, 0x41, 0x42, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49):
        return data.decode("utf-8", "replace")
    if 0x10 <= tag <= 0x1f:  # out-of-band e.g. no-value
        return None
    raise ValueError("Invalid attribute value")


def parse(data, number, group, wanted, *, strict=False):
    if len(data) < 10 or len(data) > MAX_REPLY or data[0] not in (1, 2) or data[8] != 1:
        raise ValueError("Invalid IPP response")
    code, received = struct.unpack_from(">HI", data, 2)
    if received != number or code not in ((0,) if strict else (0, 1)):
        raise ValueError("IPP request not accepted")
    pos, result, current, name, depth = 8, [], None, "", 0

    def field():
        nonlocal pos
        if pos + 2 > len(data):
            raise ValueError
        n = int.from_bytes(data[pos:pos + 2], "big")
        pos += 2 + n
        if pos > len(data):
            raise ValueError
        return data[pos - n:pos]

    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag < 0x10:
            if depth:
                raise ValueError
            if tag == 3:
                if pos != len(data):
                    raise ValueError
                return result
            current = None
            if tag == group:
                if len(result) >= 2048:
                    raise ValueError
                current = {}
                result.append(current)
            name = ""
            continue
        key, raw = field(), field()
        if tag == 0x34:
            depth += 1
            name = ""
            continue
        if tag == 0x37:
            depth -= 1
            if depth < 0:
                raise ValueError
            continue
        if depth or current is None:
            continue
        if key:
            name = key.decode("ascii")
            if name in current:
                raise ValueError("Repeated IPP attribute")
        if name not in wanted:
            continue
        decoded = value(tag, raw)
        if decoded is None:
            continue
        if name in current:
            if name not in {"document-format-supported", "printer-state-reasons",
                            "marker-types", "marker-levels", "media-ready"}:
                raise ValueError("Ambiguous IPP attribute")
            current[name].append(str(decoded))
        elif name in {"document-format-supported", "printer-state-reasons",
                      "marker-types", "marker-levels", "media-ready"}:
            current[name] = [str(decoded)]
        else:
            current[name] = decoded
    raise ValueError("Truncated IPP reply")


def request(host, operation, attrs, group, wanted, *, document=b""):
    addr = str(ipaddress.IPv4Address(host))
    number = secrets.randbelow(2**31 - 1) + 1
    body = b"".join((
        struct.pack(">BBHIB", 1, 1, operation, number, 1),
        attr(0x47, "attributes-charset", "utf-8"),
        attr(0x48, "attributes-natural-language", "en"),
        attr(0x45, "printer-uri", f"ipp://{addr}:631/ipp/print"),
        attrs, b"\x03", document,
    ))
    try:
        with closing(http.client.HTTPConnection(addr, 631, timeout=12 if document else 5)) as conn:
            conn.request("POST", "/ipp/print", body, {"Content-Type": "application/ipp", "Connection":"close"})
            with conn.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() != "application/ipp":
                    raise ValueError("IPP transport failed")
                data = response.read(MAX_REPLY + 1)
    except http.client.HTTPException as exc:
        raise OSError("IPP transport failed") from exc
    return parse(data, number, group, wanted, strict=operation in (2, 4))


def status(host):
    fields, = request(host, 11, attr(0x44, "requested-attributes", PRINTER), 4, PRINTER)
    fields["printer-state"] = {3:"idle", 4:"processing", 5:"stopped"}.get(fields["printer-state"], "unknown")
    return {k: ",".join(v) if isinstance(v, list) else str(v) for k, v in fields.items()}


def jobs(host, selector):
    attrs = attr(0x44, "which-jobs", selector) + attr(0x44, "requested-attributes", JOBS)
    return request(host, 10, attrs, 2, JOBS)


def photo(host, media, jpeg=None):
    attrs = b"".join((
        attr(0x42, "job-name", "照片"), attr(0x49, "document-format", "image/jpeg"),
        attr(0x22, "ipp-attribute-fidelity", b"\x01"), b"\x02",
        attr(0x21, "copies", struct.pack(">i", 1)), attr(0x44, "media", media),
        attr(0x44, "print-scaling", "fit"),
    ))
    return request(host, 4 if jpeg is None else 2, attrs, 2, ("job-id",), document=jpeg or b"")
