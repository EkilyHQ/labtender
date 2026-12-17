"""LAN address hints for already configured devices. No subnet probing."""

import ipaddress
import windows_host
import os
import re
import socket
import subprocess
import time

from photo import printer_uuid


def usable(host, lan, local):
    """A hint must be an on-link unicast address, never the collector itself."""
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return (
        ip in lan and ip.is_private and not ip.is_loopback and not ip.is_link_local
        and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified
        and ip not in (lan.network_address, lan.broadcast_address)
        and str(ip) not in local
    )


def bambu_announcement(packet, source):
    """Only trust a plain source-matched location as a *hint*, never as a URL."""
    if len(packet) > 4096 or not packet.startswith(b"NOTIFY * HTTP/1.1\r\n"):
        return None
    headers = {}
    for line in packet.split(b"\r\n")[1:]:
        if not line:
            break
        key, _, value = line.partition(b":")
        key = key.lower()
        if key in (b"usn", b"location", b"nts", b"devmodel.bambu.com"):
            if key in headers:
                return None
            headers[key] = value.strip()
    if (headers.get(b"location") == source.encode()
            and headers.get(b"nts", b"ssdp:alive").lower() == b"ssdp:alive"
            and re.fullmatch(rb"[A-Za-z0-9]{8,32}", headers.get(b"usn", b""))):
        raw = headers.get(b"devmodel.bambu.com", b"")
        model = raw.decode().strip() if re.fullmatch(rb"[ -~]{1,96}", raw) else ""
        return headers[b"usn"].decode(), model
    return None


def announcement(packet, source):
    hint = bambu_announcement(packet, source)
    return hint[0] if hint else None


def bind_lan(sock, interface):
    # On Linux also reject datagrams arriving over VPNs or other adapters.
    if interface and hasattr(socket, "SO_BINDTODEVICE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")


def listen(port, address, interface):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        bind_lan(sock, interface)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", port))
        group = socket.inet_aton("239.255.255.250") + socket.inet_aton(address)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group)
        sock.setblocking(False)
        return sock
    except OSError:
        sock.close()
        raise


class Announcements:
    """Rejoin the configured LAN when the collector itself changes address."""

    def __init__(self):
        self.address = None
        self.sockets = {}
        self.seen = {}
        self.retry = 0

    def close(self):
        for sock in self.sockets.values():
            sock.close()
        self.sockets.clear()
        self.address = None
        self.seen.clear()
        self.retry = 0

    def read(self, address, serials, lan, local):
        now = time.monotonic()
        if not serials or address != self.address:
            self.close()
        if not address or not serials:
            return {}
        if len(self.sockets) < 2 and now >= self.retry:
            self.address = address
            for port in (1990, 2021):
                if port not in self.sockets:
                    try:
                        self.sockets[port] = listen(port, address, local.get(address))
                    except OSError:
                        self.retry = now + 30
        self.seen = {key: {ip: stamp for ip, stamp in hits.items() if now - stamp < 30}
                     for key, hits in self.seen.items() if key in serials}
        for sock in self.sockets.values():
            # A busy multicast segment must not starve the dashboard event loop.
            for _ in range(64):
                try:
                    data, (source, _) = sock.recvfrom(4097)
                except BlockingIOError:
                    break
                except OSError:
                    self.close()
                    return {}
                serial = announcement(data, source)
                if serial in serials and usable(source, lan, local):
                    hits = self.seen.setdefault(serial, {})
                    if len(hits) < 3 or source in hits:
                        hits[source] = now
        return {key: set(hits) for key, hits in self.seen.items()}


def ipp_hosts(known):
    """Resolve only local IPP service names advertising a known printer UUID.

    Fixed executable and format, no shell, URI, path or command from service data.
    The caller filters the resulting IPv4s and verifies printer-uuid over IPP.
    """
    if os.name == "nt" or windows_host.bundled_mac():
        rows = windows_host.ipp_services(list(windows_host.networks()))
        hosts = {}
        for host, uid in rows:
            if uid in known:
                hosts.setdefault(uid, set()).add(host)
        return hosts
    result = subprocess.run(
        ["/usr/bin/ippfind", "-T", "3", "_ipp._tcp", "--exec", "/usr/bin/printf",
         "%s|%s|%s\\n", "{service_hostname}", "{service_port}", "{txt_uuid}", ";"],
        capture_output=True, timeout=7, text=True, errors="replace",
    )
    if result.returncode not in (0, 1):
        raise OSError("IPP discovery unavailable")
    names = {}
    for line in result.stdout.splitlines():
        fields = line.split("|")
        if len(fields) != 3 or fields[1] != "631":
            continue
        key = printer_uuid(fields[2])
        name = fields[0].lower().removesuffix(".")
        if key in known and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local", name):
            names.setdefault(key, set()).add(name)
    hosts = {}
    for key, entries in names.items():
        if len(entries) != 1:
            continue
        try:
            lookup = subprocess.run(
                ["/usr/bin/getent", "ahostsv4", next(iter(entries))],
                capture_output=True, timeout=4, text=True, errors="replace", check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            continue
        hosts[key] = {line.split()[0] for line in lookup.stdout.splitlines() if line.strip()}
    return hosts
