"""Passive Makera status broadcasts. Never connect to the advertised port."""

import ipaddress
import socket
import threading
import time

from device_templates import BUILTINS
from discovery import bind_lan, usable

DEFAULT = BUILTINS["makera-cnc"]
CNC_MODEL = DEFAULT["model"]


def parse_status(packet, source, options):
    try:
        fields = packet.decode("utf8").strip().split(",")
        if len(fields) != options["columns"]:
            return
        name, host, port, status = (
            fields[options[k + "Column"] - 1]
            for k in ("name", "address", "port", "status")
        )
    except ValueError:
        return
    if (
        host == source
        and 0 < len(name) <= 128 and name.isprintable()
        and port.isascii() and port.isdecimal() and 1 <= len(port) <= 5
        and 0 < int(port) <= 65535
        and 0 < len(status) <= 64
        and status.isprintable()
    ):
        return name, status


class CNC:
    def __init__(self, row, options=None, lan=None):
        self.lan = ipaddress.ip_network(lan) if lan else None
        self.interface = None
        self.options = options or DEFAULT["options"]
        self.info = dict(
            id=row["id"],
            name=row["name"],
            model=row.get("model", CNC_MODEL),
            kind="cnc",
        )
        self.host = row["host"]
        self.ending = threading.Event()
        self.worker = threading.Thread(target=self.listen, daemon=True)
        self.latest = (None, None)
        self.broadcast_name = row.get("broadcast_name")
        self.lock = threading.Lock()
        self.offers = {}
        self.ambiguous_until = 0

    def start(self):
        self.worker.start()

    def stop(self):
        self.ending.set()
        self.worker.join(timeout=2)

    def accept(self, packet, source):
        if self.lan and not usable(source, self.lan, {}):
            return
        result = parse_status(packet, source, self.options)
        if result is None:
            return
        name, status = result
        with self.lock:
            if source == self.host:
                if self.broadcast_name and name != self.broadcast_name:
                    return
                self.broadcast_name = name
                self.latest = (time.time(), status)
                self.offers.clear()
            elif name == (self.broadcast_name or self.info["name"]):
                # Names are only hints. Never update telemetry from another IP.
                now = time.monotonic()
                self.expire(now)
                if source not in self.offers and len(self.offers) >= 2:
                    self.ambiguous_until = now + self.options["timeout"]
                    return
                first = self.offers.get(source, (now, now, name))[0]
                self.offers[source] = (first, now, name)

    def expire(self, now):
        self.offers = {
            host: item for host, item in self.offers.items()
            if now - item[1] < self.options["timeout"]
            and item[2] == (self.broadcast_name or self.info["name"])
        }

    def suggestions(self):
        with self.lock:
            now = time.monotonic()
            self.expire(now)
            if now < self.ambiguous_until or len(self.offers) > 1:
                return None  # conflicting broadcasts
            return [host for host, (first, last, _) in self.offers.items()
                    if last - first >= 0.4]

    def listen(self):
        while not self.ending.is_set():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    bind_lan(sock, self.interface)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(("", 3333))
                    sock.settimeout(1)
                    while not self.ending.is_set():
                        try:
                            packet, addr = sock.recvfrom(2048)
                            self.accept(packet, addr[0])
                        except TimeoutError:
                            pass
            except OSError:
                self.ending.wait(5)

    def snapshot(self):
        stamp, status = self.latest
        fresh = bool(stamp and time.time() - stamp < self.options["timeout"])
        return self.info | dict(
            updated=stamp,
            online=fresh,
            connection="live" if fresh else "offline",
            state=status if fresh else "UNKNOWN",
            errors=[],
        )
