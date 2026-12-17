"""Desktop collector bootstrap. Local administration and on-link device connections."""
import ipaddress
import json
import socket
import sys
from pathlib import Path

import psutil
from fastapi import HTTPException

PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def bundled_mac():
    return sys.platform == "darwin" and Path(__file__).with_name("mac_node.py").is_file()


def networks():
    live = psutil.net_if_stats()
    for name, addresses in psutil.net_if_addrs().items():
        if (name not in live or not live[name].isup or "tailscale" in name.casefold()
                or sys.platform == "darwin" and name.startswith(("utun", "awdl", "llw", "p2p"))):
            continue
        for a in addresses:
            if a.family != socket.AF_INET or not a.netmask:
                continue
            try:
                net = ipaddress.IPv4Interface(f"{a.address}/{a.netmask}").network
            except ValueError:
                continue
            if any(net.subnet_of(block) for block in PRIVATE):
                yield name, net, a.address


def select_lan(host):
    try:
        if not isinstance(host, str):
            raise ValueError
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        raise HTTPException(400, "请填写设备的局域网 IPv4 地址") from None
    rows = list(networks())
    matches = {(name, str(net)) for name, net, _ in rows if ip in net
               and ip not in (net.network_address, net.broadcast_address)}
    if len(matches) != 1 or any(str(ip) == address for _, _, address in rows):
        raise HTTPException(400, "请让电脑和设备接入同一局域网，填写设备的局域网 IPv4 地址")
    return matches.pop()


def load(home, persist):
    path = home / "config.json"
    if path.exists():
        cfg = json.loads(path.read_bytes())
    else:
        # It is valid to install before joining Wi-Fi or installing Tailscale.
        cfg = dict(devices=[], hosts=[], interface=None, lan="127.0.0.0/8",
                   local_only=True, lan_management=True)
        persist(path, cfg)
    if not cfg.get("local_only"):
        raise ValueError("Expected a local desktop installation")
    return cfg


def ipp_services(interfaces, seconds=3):
    """Keep address recovery on the same scoped service browser as onboarding."""
    from lan_discovery import IPP, browse

    found = set()
    if interfaces:
        browse(interfaces, {IPP}, lambda n: found.add((n.host, n.identity or None)), seconds)
    return found
