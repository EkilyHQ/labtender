"""Recover configured LAN devices without treating an IP as a durable identity."""

import asyncio
import ipaddress
import logging
import subprocess
import time
from collections import Counter

from device_adapters import DRIVERS, adapter
from device_support import configured
from discovery import Announcements, ipp_hosts, usable

log = logging.getLogger(__name__)


def learned(row, device):
    """Private, instance-specific identity. Never accepted as a form/template field."""
    value = getattr(device, "ipp_uuid", None)
    if value and not row.get("ipp_uuid"):
        return row | {"ipp_uuid": value}
    return row


def free_moves(rows, proposals):
    """Allow a whole verified permutation, never half a swap or duplicate targets."""
    counts = Counter(proposals.values())
    moves = {key: addr for key, addr in proposals.items() if counts[addr] == 1}
    while True:
        reserved = {row["host"] for row in rows if row["id"] not in moves}
        safe = {key: addr for key, addr in moves.items() if addr not in reserved}
        if safe == moves:
            return safe
        moves = safe


class AddressRecovery:
    def __init__(self, config, templates, devices, home, lock, save):
        self.config = config
        self.templates = templates
        self.devices = devices
        self.home = home
        self.lock = lock
        self.save = save
        self.local = lambda: {}
        self.announcements = Announcements()
        self.lan = ipaddress.ip_network(config["lan"]) if config.get("lan") else None
        self.status = {}
        self.retry = {}
        self.bound = None
        self.ipp_next = 0
        self.ipp_seen = {}

    def address(self):
        iface = self.config.get("interface")
        if not iface or iface == "tailscale0" or not self.lan:
            return None
        return next((ip for ip, name in self.local().items()
                     if name == iface and usable(ip, self.lan, {})), None)

    def driver(self, row):
        return self.templates.get(row["templateId"], {}).get("driver")

    def describe(self, row, online):
        """Only the management API receives address hints."""
        driver = self.driver(row)
        automatic = driver == "bambu" or (driver == "ipp" and row.get("ipp_uuid"))
        mode = "auto" if automatic else "manual"
        result = dict(mode=mode)
        if row.get("previous_host"):
            result["previous"] = row["previous_host"]
        if online or not row["enabled"]:
            return result
        if mode == "auto" and row["id"] in self.status:
            result["status"] = self.status[row["id"]]
        return result

    async def run(self, local):
        self.local = local
        try:
            while True:
                try:
                    await self.step()
                except Exception as exc:
                    # Discovery is optional. Keep manual connections and collection alive.
                    log.warning("Address recovery deferred (%s)", type(exc).__name__)
                    await asyncio.sleep(15)
                await asyncio.sleep(2)
        finally:
            self.announcements.close()

    def learn(self, live):
        rows = self.config["devices"]
        active = {id(row) for row in configured(self.config) if row.get("enabled") and row.get("id") in live}
        updated = [learned(row, live[row["id"]]) if id(row) in active else row for row in rows]
        if updated != rows:
            self.save(updated, False)

    async def step(self):
        if self.lock.locked():
            return
        live = {d.info["id"]: d for d in self.devices}
        async with self.lock:
            self.learn(live)
        rows = self.config["devices"]
        address = self.address()
        watched = {row["id"]: row for row in configured(self.config)
                   if row["enabled"] and row["id"] in live
                   and not getattr(live[row["id"]], "studio_overlay", False)
                   and self.driver(row) in ("bambu", "ipp")}
        serials = {d["serial"] for d in watched.values() if self.driver(d) == "bambu"}
        if address != self.bound:
            self.bound = address
            self.ipp_seen = {}
            self.ipp_next = 0
        seen = self.announcements.read(address, serials, self.lan, self.local())
        if not address:
            return
        offline = {key: row for key, row in watched.items() if not live[key].snapshot()["online"]}
        self.retry = {key: t for key, t in self.retry.items()
                      if key in offline and t > time.monotonic()}
        self.status = {key: state for key, state in self.status.items() if key in self.retry}
        uuids = {row["ipp_uuid"] for row in offline.values() if row.get("ipp_uuid")}
        if uuids and time.monotonic() >= self.ipp_next:
            try:
                self.ipp_seen = await asyncio.to_thread(ipp_hosts, uuids)
            except (OSError, subprocess.SubprocessError):
                self.ipp_seen = {}
                for key, row in offline.items():
                    if row.get("ipp_uuid"):
                        self.status[key] = "unavailable"
                        self.retry[key] = time.monotonic() + 30
            self.ipp_next = time.monotonic() + 30
        if self.config["devices"] is not rows or self.address() != address:
            return
        proposals = {}
        for key, row in offline.items():
            if key in self.retry:
                continue
            if self.driver(row) == "bambu":
                hits = seen.get(row["serial"], set())
                if not self.announcements.sockets:
                    self.status[key] = "unavailable"
            else:
                hits = self.ipp_seen.get(row.get("ipp_uuid"), set())
            options = {ip for ip in hits if usable(ip, self.lan, self.local())}
            if len(options) > 1:
                self.status[key] = "conflict"
            elif options and row["host"] not in options:
                proposals[key] = options.pop()
        moves = free_moves(configured(self.config), proposals)
        for key in proposals.keys() - moves.keys():
            self.status[key] = "conflict"
        if moves:
            await self.reconnect(address, offline, live, moves)

    async def reconnect(self, address, offline, live, moves):
        # A probe uses the regular pinned driver. Never open a camera or issue controls.
        probes = {}
        retired = []

        async def verify(key, host):
            row = offline[key]
            spec = self.templates[row["templateId"]]
            driver = DRIVERS[spec["driver"]]
            self.status[key] = "checking"
            try:
                device = probes[key] = adapter(row | dict(host=host), spec, self.home, self.config["lan"])
                if spec["driver"] == "bambu":
                    previous = live[key]
                    with previous.lock:
                        prior = previous.events.terminal
                        device.events.terminal = prior.copy() if prior else None
                device.start()
                checks = await driver.inspect(device, False)
                if (checks.get(driver.required) and checks.get("identity")
                        and (spec["driver"] != "ipp" or device.ipp_uuid == row["ipp_uuid"])):
                    return True
            except Exception as exc:
                log.warning("Device address check failed (%s)", type(exc).__name__)
            self.status[key] = "failed"
            self.retry[key] = time.monotonic() + 45
            return False

        try:
            results = await asyncio.gather(*(verify(k, ip) for k, ip in moves.items()))
            async with self.lock:
                if address != self.address():
                    return
                rows = self.config["devices"]
                supported = configured(self.config)
                current = {r["id"]: r for r in supported}
                ready = {
                    key: moves[key] for key, passed in zip(moves, results)
                    if passed and current.get(key) is offline[key] and live[key] in self.devices
                    and not live[key].snapshot()["online"] and probes[key].snapshot()["online"]
                    and usable(moves[key], self.lan, self.local())
                }
                safe = free_moves(supported, ready)
                for key in ready.keys() - safe.keys():
                    self.status[key] = "conflict"
                if not safe:
                    return
                updated = [row | dict(host=safe[row["id"]], previous_host=row["host"])
                           if current.get(row.get("id")) is row and row["id"] in safe else row for row in rows]
                try:
                    self.save(updated, True)
                except OSError:
                    for key in safe:
                        self.status[key] = "saveError"
                        self.retry[key] = time.monotonic() + 45
                    return
                for key in safe:
                    old = live[key]
                    self.devices[self.devices.index(old)] = probes.pop(key)
                    self.status.pop(key, None)
                    retired.append(old)
        finally:
            # Drain old clients and unused probes outside the management lock.
            # A detached task can be cancelled before it even reaches the executor.
            await asyncio.gather(*(asyncio.to_thread(p.stop) for p in (*retired, *probes.values())),
                                 return_exceptions=True)
