"""A bounded, unauthenticated, read-only JSON adapter for local status endpoints."""

import asyncio
import ipaddress
import json
import math
import re
import socket
import time

import httpx
import psutil

from telemetry import fresh_sample

MAX_BODY = 64 * 1024
DEMO_DOCUMENT = {"data": {"temperature": 24.6, "humidity": 53}}


def check_endpoint(row, network):
    # The template cannot set a URL. Check the private instance again at poll
    # time in case an interface changed after the device was configured.
    ip = ipaddress.IPv4Address(row["host"])
    lan = ipaddress.IPv4Network(network)
    if (
        ip not in lan
        or not ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or ip in (lan.network_address, lan.broadcast_address)
        or any(
            a.family == socket.AF_INET and a.address == str(ip)
            for addresses in psutil.net_if_addrs().values()
            for a in addresses
        )
    ):
        raise ValueError("Invalid local address")
    port, path = row.get("port"), row.get("path")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    if (
        not isinstance(path, str)
        or len(path) > 160
        or not re.fullmatch(r"/[A-Za-z0-9_./~-]*", path)
        or "//" in path
        or any(part.startswith(".") for part in path.split("/"))
    ):
        raise ValueError("Invalid status path")


def extract(document, fields):
    """Dotted object keys and zero-based array indices. No expressions or code."""
    values = []
    for field in fields:
        value = document
        for part in field["path"].split("."):
            if isinstance(value, dict):
                value = value.get(part)
            elif (
                isinstance(value, list)
                and part.isascii()
                and part.isdigit()
                and int(part) < len(value)
            ):
                value = value[int(part)]
            else:
                value = None
                break
        if isinstance(value, str):
            value = value.strip()
            if not value.isprintable() or not 1 <= len(value) <= 80:
                value = None
        elif type(value) in (float, int):
            if abs(value) > 2**53 - 1 or not math.isfinite(value):
                value = None
        elif not isinstance(value, bool):
            value = None
        values.append(dict(label=field["label"], unit=field["unit"], value=value))
    return values


async def fetch_document(row, network):
    check_endpoint(row, network)
    url = f"http://{row['host']}:{row['port']}{row['path']}"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    async with (
        asyncio.timeout(5),
        httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=4) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if (
            response.status_code != 200
            or response.headers.get("content-encoding", "identity") != "identity"
        ):
            raise ValueError("Invalid status response")
        body = bytearray()
        async for block in response.aiter_raw():
            if len(body) + len(block) > MAX_BODY:
                raise ValueError("Status too large")
            body.extend(block)
    return json.loads(body.decode("utf-8"))


class JsonDevice:
    """Keep only the selected scalars. Polls are serial and cancellable."""

    def __init__(self, row, network, definition):
        self.info = {"id": row["id"], "name": row["name"]}
        self.endpoint = {k: row[k] for k in ("host", "port", "path")}
        self.network = network
        self.definition = definition
        self.worker = None
        self.ready = asyncio.Event()
        self.wake = asyncio.Event()
        self.updated = None
        self.updated_tick = None
        self.values = None
        self.received = False

    def configure(self, definition):
        if all(self.definition[k] == definition[k] for k in ("interval", "metrics")):
            return
        self.definition = definition
        self.values = None
        self.received = False
        self.wake.set()

    def start(self):
        self.worker = asyncio.create_task(self.poll())

    def stop(self):
        if self.worker:
            self.worker.get_loop().call_soon_threadsafe(self.worker.cancel)

    async def poll(self):
        while True:
            self.wake.clear()
            spec = self.definition
            self.received = False
            try:
                data = await fetch_document(self.endpoint, self.network)
                stamp, tick = time.time(), time.monotonic()
                self.received = True
                values = extract(data, spec["metrics"])
                del data
                if not any(item["value"] is not None for item in values):
                    values = None
            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                RecursionError,
                OverflowError,
            ):
                values = None
            if self.definition is not spec:
                continue
            self.values = values
            if values:
                self.updated, self.updated_tick = stamp, tick
            self.ready.set()
            try:
                await asyncio.wait_for(self.wake.wait(), spec["interval"])
            except TimeoutError:
                pass

    def snapshot(self):
        fresh = bool(
            self.values
            and fresh_sample(self.updated, self.updated_tick, self.definition["interval"] + 10)
        )
        return self.info | dict(
            updated=self.updated,
            online=fresh,
            connection="live" if fresh else ("stale" if self.updated else "offline"),
            state="ONLINE" if fresh else "UNKNOWN",
            errors=["未匹配到有效字段"] if self.received and not self.values else [],
            metrics=self.values if fresh else extract({}, self.definition["metrics"]),
        )
