"""Read-only Telegram references. No tokens or action URLs in the payload."""
import base64
from html import escape
import io
import ipaddress
import json
import re

from PIL import Image


def remote(room, active):
    # Use a native Tailscale endpoint of the studio Pi, never a LAN or forwarded host.
    for member in active.values():
        node = member["node"]
        local = node == room.identity["nodeId"]
        pk = None if local else room.compute_member(node)
        if not local and not pk:
            continue
        link = room.identity if local else room.links[pk]
        if not re.fullmatch(r"(?:树莓派|(?:raspberry\s*)?pi)\s*3", link.get("name") or member["name"], re.I):
            continue
        ip = (room.tail.ip if room.tail else None) if local else room.overlay_target(pk)
        try:
            addr = ipaddress.IPv4Address(str(ip))
        except ValueError:
            continue
        if addr in ipaddress.ip_network("100.64.0.0/10"):
            return str(addr)


def jpeg(raw):
    with Image.open(io.BytesIO(raw)) as image:
        w, h = image.size
        if w*h > 12000000 or max(w,h) > 20*min(w,h):
            return None
        image.thumbnail((1280,1280))
        buf = io.BytesIO()
        image.convert("RGB").save(buf, "JPEG", quality=88)
        return buf.getvalue()


def render(card, text, detail, ip, photo):
    kind, key = card["type"], card["key"]
    prefix = card["node"] + "/"
    device = "device/" + prefix + card["device"]
    path = device
    label = card["label"]
    title = {"task":"🖨 打印任务", "material":"🧵 耗材", "device":"🖨 设备", "file":"📁 工作室文件"}[kind]
    lines = []
    if kind == "task":
        path = "task/" + prefix + key
        state = {"FINISH":"已完成","FAILED":"失败","RUNNING":"打印中","PAUSE":"已暂停",
                 "CANCELED":"已取消","CANCELLED":"已取消","PREPARE":"准备中"}.get(detail.get("state"))
        if state:
            title += " · " + state
        data = detail.get("slice") or {}
        stats = []
        if isinstance(data.get("seconds"), (int,float)):
            stats.append(f"⏱ {round(data['seconds']/60)} 分钟")
        if isinstance(data.get("grams"), (int,float)):
            stats.append(f"🧵 {data['grams']:.2f} g")
        if detail.get("estimatedCost"):
            stats.append("💰 " + str(detail["estimatedCost"])[:40])
        if stats:
            lines.append("预计  " + "　".join(stats))
    elif kind == "file":
        path = "file/" + key
    elif kind == "material":
        raw = json.dumps([card["node"],card["device"],key], ensure_ascii=False).encode()
        path = "material/" + base64.urlsafe_b64encode(raw).decode().rstrip("=")
        if key.startswith(("roll:", "ribbon:", "source:")):
            key = label.partition(" · ")[0]
        label = re.sub(r" · #[a-fA-F0-9]{6}(?= · |$)", "", label.removeprefix(key+" · "))
        lines.append("📍 " + key[:96])
        p = detail.get("remaining")
        if type(p) in (int,float) and 0 <= p <= 100:
            n = round(p/10)
            lines.append("▰"*n + "▱"*(10-n) + f"  {p:g}%")
    elif "online" in detail:
        title += " · " + ("在线" if detail["online"] else "离线")
    name, _, owner = label.partition(" · ")
    parts = ["<b>"+escape(title)+"</b>", "<b>"+escape(name)+"</b>"]
    parts.extend(escape(v) for v in [owner,*lines] if v)
    if text.strip(" ·"):
        parts.append(escape(text.removesuffix(" · ")[:(420 if photo else 3400)]))
    hosts = [("💻 本机","127.0.0.1")]
    if ip:
        hosts.append(("🌐 远程",ip))
    paths = [("打开",path)]
    if kind == "task":
        paths.append(("查看设备",device))
    rows = [[dict(text=name+action,url=f"http://{host}:8080/#{route}") for name,host in hosts]
            for action,route in paths]
    return dict(parse_mode="HTML", reply_markup=json.dumps(dict(inline_keyboard=rows),ensure_ascii=False),
                **{"caption" if photo else "text":"\n".join(parts)})
