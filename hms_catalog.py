"""Offline Bambu Studio HMS descriptions. Only the explicit sync command uses HTTP."""

import argparse
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

ROOT = Path(__file__).with_name("hms")
MAX_BYTES = 4 * 1024 * 1024
PREFIX = re.compile(r"[A-Z0-9]{3}")


def family(serial):
    value = serial[:3].upper() if isinstance(serial, str) else ""
    return value if PREFIX.fullmatch(value) else ""


def parse(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("HMS file too large")
    doc = json.loads(raw)
    if doc["result"] != 0:
        raise ValueError("HMS query failed")
    block = doc["data"]["device_hms"]
    version = int(block["ver"])
    messages = {}
    for row in block["zh-cn"]:
        code, text = row["ecode"].upper(), row["intro"].strip()
        if not re.fullmatch("[0-9A-F]{16}", code) or len(text) > 1024:
            raise ValueError("Invalid HMS entry")
        # Studio takes the first occurrence. Blank intros are internal codes.
        messages.setdefault(code, text)
    if version <= 0 or not any(messages.values()):
        raise ValueError("Empty HMS dictionary")
    return version, messages


def path(prefix):
    if not PREFIX.fullmatch(prefix):
        raise ValueError("Expected a three-character device prefix")
    return ROOT / f"hms_zh-cn_{prefix}.json"


INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError)


@lru_cache(maxsize=32)
def catalog(prefix):
    if not prefix:
        return None
    try:
        return parse(path(prefix).read_bytes())[1]
    except INVALID:
        logging.warning("HMS dictionary unavailable for %s", prefix)
        return None


def sync(prefix, source=None):
    target = path(prefix)
    if source:
        raw = (source / target.name).read_bytes()
    else:
        # BambuStudio DevHMSQuery.cpp: only the device family, never its serial.
        url = f"https://e.bambulab.com/query.php?lang=zh-cn&d={prefix}"
        request = Request(url, headers={'User-Agent': 'Labtender/1.0', 'Accept': 'application/json'})
        with urlopen(request, timeout=20) as response:
            raw = response.read(MAX_BYTES + 1)
    version, messages = parse(raw)
    if target.exists():
        try:
            prior, _ = parse(target.read_bytes())
        except INVALID:
            prior = 0
        if version < prior:
            raise ValueError("Refusing to downgrade the installed dictionary")
    ROOT.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=ROOT, delete=False) as output:
        output.write(raw)
    Path(output.name).replace(target)
    catalog.cache_clear()
    print(prefix, version, sum(bool(v) for v in messages.values()), "/", len(messages))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefixes", nargs="+", help="Three-character model prefixes only")
    parser.add_argument("--source", type=Path, help="Offline Bambu Studio resources/hms directory")
    args = parser.parse_args()
    failed = False
    for prefix in args.prefixes:
        try:
            sync(prefix.upper(), args.source)
        except INVALID as exc:
            failed = True
            logging.error("HMS sync failed for %s: %s", family(prefix), exc)
    raise SystemExit(int(failed))
