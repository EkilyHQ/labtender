"""Short, shared LAN discovery windows for the local Add Device form.

Packets only populate suggestions. Never follow URLs, connect to devices, send
credentials, run template code, or change a configured address here.
"""

import asyncio
import ipaddress
import queue
import select
import socket
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass

import windows_host
from cnc import parse_status
from discovery import bambu_announcement, bind_lan, listen, usable
from photo import printer_uuid

IPP = "_ipp._tcp.local."
WINDOW = 15
MAX_HINTS = 64


@dataclass(frozen=True)
class Notice:
    host: str
    driver: str
    identity: str = ""
    name: str = ""
    models: tuple = ()
    service: str = ""
    port: int = 0
    manufacturer: str = ""
    # UDP layouts are tested against the actual packet, not just the device name.
    layouts: tuple = ()


def local_interfaces(config):
    rows = list(windows_host.networks())
    # Only a fresh Windows installation can choose its LAN on first connection.
    if not config.get("local_only") or config.get("devices"):
        rows = [
            r for r in rows if r[0] == config.get("interface") and str(r[1]) == config.get("lan")
        ]
    return rows[:8]


def on_link(host, rows):
    local = {addr for _, _, addr in rows}
    return len({(name, net) for name, net, _ in rows if usable(host, net, local)}) == 1


def matches(hint, templates):
    result = []
    for key, spec in templates.items():
        rule = spec.get("discovery")
        if not rule or spec["driver"] != hint.driver:
            continue
        if hint.driver in ("ipp", "bambu"):
            if (
                hint.driver == "ipp"
                and hint.manufacturer
                and hint.manufacturer.casefold() != spec["options"]["manufacturer"].casefold()
            ):
                continue
            aliases = {x.casefold() for x in rule["models"]}
            if not any(model.casefold() in aliases for model in hint.models):
                continue
        else:
            if hint.driver == "udp-status" and key not in hint.layouts:
                continue
            if hint.driver == "http-json" and rule["service"] != hint.service:
                continue
            if not hint.name.casefold().startswith(rule["namePrefix"].casefold()):
                continue
        result.append(key)
    return result


def suggestions(notices, templates, devices):
    known_hosts = {d.get("host") for d in devices}
    known_ids = {d.get(k) for d in devices for k in ("serial", "ipp_uuid", "broadcast_name")}
    hosts, identities = {}, {}
    for n in notices:
        hosts.setdefault((n.host, n.driver, n.port), set()).add(n)
        if n.identity:
            identities.setdefault((n.driver, n.identity), set()).add(n.host)
    result = []
    for (host, driver, port), rows in hosts.items():
        if host in known_hosts or len(rows) != 1:
            continue
        n = next(iter(rows))
        if n.identity and (n.identity in known_ids or len(identities[driver, n.identity]) != 1):
            continue
        found = matches(n, templates)
        # Never list unrelated web services. Printers without reliable model
        # metadata may still be chosen manually from the same driver family.
        if not found and driver in ("http-json", "udp-status"):
            continue
        row = dict(
            host=host, driver=driver, templates=found, name=n.name, model=next(iter(n.models), "")
        )
        if driver == "bambu":
            row["serial"] = n.identity
        if driver == "http-json":
            row.update(port=port, service=n.service)
        result.append(row)
    return sorted(
        result, key=lambda r: (not r["templates"], ipaddress.IPv4Address(r["host"]), r["driver"])
    )[:24]


def from_packet(data, host, port, udp):
    if len(data) > 4096:
        return
    if port != 3333:
        if result := bambu_announcement(data, host):
            serial, model = result
            yield Notice(host, "bambu", serial, models=(model,) if model else ())
        return
    names = {}
    for key, spec in udp.items():
        row = parse_status(data, host, spec["options"])
        if row:
            names.setdefault(row[0], []).append(key)
    for name, keys in names.items():
        yield Notice(host, "udp-status", name, name[:64], layouts=tuple(keys))


def from_service(kind, name, info, addresses):
    """Use only local service metadata, never TXT paths or URLs."""
    if not name.casefold().endswith("." + kind.casefold()) or not 1 <= info.port <= 65535:
        return
    label = name[: -len(kind) - 1].strip()
    if not label or len(label) > 64 or not label.isprintable():
        return
    if kind == IPP:
        if info.port != 631:
            return
        attrs = {k.lower(): v for k, v in info.properties.items() if isinstance(k, bytes)}

        def field(key):
            value = attrs.get(key)
            if not isinstance(value, bytes) or len(value) > 256:
                return ""
            text = value.decode("utf-8", "replace").strip()
            return text if text.isprintable() and len(text) <= 96 else ""

        uid = printer_uuid(field(b"uuid")) or ""
        maker, model = field(b"usb_mfg"), field(b"usb_mdl")
        # A printer's display name/ty can be a generic OEM string.
        models = (
            [f"{maker} {model}".strip(), model]
            if model
            else [field(b"ty"), field(b"product").strip("()")]
        )
        for host in addresses:
            yield Notice(
                host,
                "ipp",
                uid,
                label,
                tuple(dict.fromkeys(filter(None, models))),
                manufacturer=maker,
            )
    else:
        for host in addresses:
            yield Notice(
                host, "http-json", name, label, service=kind.removesuffix(".local."), port=info.port
            )


def browse(rows, kinds, emit, seconds=4):
    from zeroconf import IPVersion, ServiceBrowser, ServiceStateChange, Zeroconf

    notices = queue.Queue(maxsize=100)

    def event(zeroconf, service_type, name, state_change):
        if state_change == ServiceStateChange.Added and service_type in kinds:
            try:
                notices.put_nowait((service_type, name))
            except queue.Full:
                pass

    with Zeroconf(interfaces=[r[2] for r in rows], ip_version=IPVersion.V4Only) as zc:
        browser = ServiceBrowser(zc, sorted(kinds), handlers=[event])
        try:
            until = time.monotonic() + seconds
            while (left := until - time.monotonic()) > 0:
                try:
                    kind, name = notices.get(timeout=left)
                except queue.Empty:
                    break
                info = zc.get_service_info(kind, name, timeout=550)
                if not info:
                    continue
                hosts = [h for h in info.parsed_addresses(IPVersion.V4Only) if on_link(h, rows)]
                for notice in from_service(kind, name, info, hosts):
                    emit(notice)
        finally:
            browser.cancel()


def broadcasts(rows, bambu, udp, emit, seconds=WINDOW):
    with ExitStack() as stack:
        sockets = {}
        for interface, _, addr in rows:
            for port in ([1990, 2021] if bambu else []) + ([3333] if udp else []):
                try:
                    if port == 3333:
                        if port in sockets.values():
                            continue
                        sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                        bind_lan(sock, interface)
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        sock.bind(("", port))
                        sock.setblocking(False)
                    else:
                        sock = stack.enter_context(listen(port, addr, interface))
                    sockets[sock] = port
                except OSError:
                    continue
        if not sockets:
            raise OSError("No listener")
        until = time.monotonic() + seconds
        # Limit work even in a very busy broadcast domain.
        for _ in range(4096):
            left = until - time.monotonic()
            if left <= 0:
                break
            for sock in select.select(list(sockets), [], [], left)[0]:
                try:
                    data, (host, _) = sock.recvfrom(4097)
                except (BlockingIOError, ConnectionResetError):
                    continue
                if on_link(host, rows):
                    for notice in from_packet(data, host, sockets[sock], udp):
                        emit(notice)
        unavailable = []
        if bambu and not {1990, 2021}.intersection(sockets.values()):
            unavailable.append("拓竹广播")
        if udp and 3333 not in sockets.values():
            unavailable.append("UDP 广播")
        return unavailable


class Survey:
    """One in-memory window shared by all local administrators, never persisted."""

    def __init__(self, config, templates):
        self.rows = local_interfaces(config)
        self.templates = dict(templates)
        self.lock = threading.Lock()
        self.notices = set()
        self.failures = []
        self.started = time.monotonic()
        self.task = asyncio.create_task(self.run())

    def emit(self, notice):
        with self.lock:
            if len(self.notices) < MAX_HINTS:
                self.notices.add(notice)

    async def collect(self, label, worker, *args):
        try:
            unavailable = await asyncio.to_thread(worker, self.rows, *args, self.emit)
            self.failures.extend(unavailable or [])
        except Exception:
            # A blocked multicast adapter must not disable the other protocols.
            self.failures.append(label)

    async def run(self):
        if not self.rows:
            self.failures.append("局域网接口")
            return
        rules = {k: s for k, s in self.templates.items() if s.get("discovery")}
        kinds = {
            s["discovery"]["service"] + ".local."
            for s in rules.values()
            if s["driver"] == "http-json"
        }
        if any(s["driver"] == "ipp" for s in rules.values()):
            kinds.add(IPP)
        bambu = any(s["driver"] == "bambu" for s in rules.values())
        udp = {k: s for k, s in rules.items() if s["driver"] == "udp-status"}
        work = []
        if kinds:
            work.append(self.collect("mDNS", browse, kinds))
        if bambu or udp:
            work.append(self.collect("设备广播", broadcasts, bambu, udp))
        await asyncio.gather(*work)

    def snapshot(self, devices):
        with self.lock:
            hints = suggestions(self.notices, self.templates, devices)
        return dict(scanning=not self.task.done(), devices=hints, unavailable=sorted(self.failures))


class Nearby:
    def __init__(self):
        self.active = None

    async def search(self, config, templates, refresh=False):
        job = self.active
        if not job or (
            job.task.done()
            and (
                job.templates != templates
                or job.rows != local_interfaces(config)
                or time.monotonic() - job.started > (2 if refresh else 30)
            )
        ):
            job = self.active = Survey(config, templates)
        # Polling and navigation share the same worker. Never substitute an old
        # model match after a change to the discovery rules or network.
        if job.templates != templates or job.rows != local_interfaces(config):
            return dict(scanning=True, devices=[], unavailable=[])
        return job.snapshot(config["devices"])
