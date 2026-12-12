"""Passive Makera status broadcasts. Never connect to the advertised port."""

import socket
import threading
import time

from device_templates import BUILTINS

DEFAULT = BUILTINS["makera-cnc"]
CNC_MODEL = DEFAULT["model"]


class CNC:
    def __init__(self, row, options=None):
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

    def start(self):
        self.worker.start()

    def stop(self):
        self.ending.set()
        self.worker.join(timeout=2)

    def accept(self, packet, source):
        if source != self.host:
            return
        try:
            fields = packet.decode("utf8").strip().split(",")
            if len(fields) != self.options["columns"]:
                return
            name, host, port, status = (
                fields[self.options[k + "Column"] - 1]
                for k in ("name", "address", "port", "status")
            )
        except ValueError:
            return
        if (
            host == source
            and name
            and port.isdecimal()
            and 0 < len(status) <= 64
            and status.isprintable()
        ):
            self.latest = (time.time(), status)

    def listen(self):
        while not self.ending.is_set():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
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
