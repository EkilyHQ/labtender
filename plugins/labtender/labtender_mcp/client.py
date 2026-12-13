"""One configured dashboard per server. No generic HTTP, shell or printer tool."""

import asyncio
import http.client
import ipaddress
import json
import re
from urllib.parse import quote, urlencode, urlsplit


class JobError(ValueError):
    """User-facing message without upload/confirmation tokens or HTTP internals."""


class Rejected(JobError):
    """An explicit refusal before submitting the physical operation."""


def dashboard_url(url: str) -> str:
    if type(url) is not str or len(url) > 256:
        raise JobError("无效的看板地址")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise JobError("无效的看板地址") from None
    host = parsed.hostname or ""
    if (
        parsed.scheme != "http"
        or not host
        or parsed.path not in ("", "/")
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]+)?", parsed.netloc.lower())
        or port == 0
        or not url.isascii()
        or not url.isprintable()
        or url.strip() != url
    ):
        raise JobError("请填写可信的局域网看板地址，例如 http://lab.local:8080")
    if host != "localhost" and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.local", host):
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            raise JobError("只支持本机、.local 主机名或内网 IPv4 地址") from None
        if not any(
            ip in ipaddress.ip_network(net)
            for net in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
        ):
            raise JobError("看板必须是可信的局域网或本机地址")
    return f"http://{host}" + (f":{port}" if port and port != 80 else "")


def device_path(device: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device):
        raise JobError("请选择 list_devices 返回的设备 ID")
    return "/api/v1/devices/" + device


MAX_REPLY = 8 * 1024**2


class Dashboard:
    def __init__(self, url: str):
        self.url = dashboard_url(url)

    def _exchange(self, method, path, *, params=None, content=None, headers=None, **options):
        # One direct HTTP connection. Do not follow redirects or consult proxy settings.
        target = urlsplit(self.url)
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=5)
        headers = dict(headers or {})
        if params:
            path += "?" + urlencode(params)
        if "json" in options:
            headers["Content-Type"] = "application/json"
            content = json.dumps(options["json"], ensure_ascii=False).encode()
        try:
            conn.connect()
            conn.sock.settimeout(175 if path.endswith("/start") else 45)
            conn.request(method, path, body=content, headers=headers)
            with conn.getresponse() as response:
                return response.status, response.read(MAX_REPLY + 1), response.getheader("x-captured-at")
        finally:
            conn.close()

    async def exchange(self, method, path, **kwargs):
        return await asyncio.to_thread(self._exchange, method, path, **kwargs)

    async def request(self, method, path, *, image=False, **kwargs):
        try:
            status, body, stamp = await self.exchange(method, path, **kwargs)
            if len(body) > MAX_REPLY:
                raise JobError("看板响应过大，请缩小查询范围")
            if status == 403:
                raise Rejected("当前连接无权执行此操作，请检查看板地址、受信网络和管理权限")
            if not 200 <= status < 300:
                detail = ""
                if status in (400, 404, 408, 409, 413, 422, 503):
                    try:
                        data = json.loads(body)
                        if isinstance(data, dict) and isinstance(data.get("detail"), str):
                            detail = data["detail"][:240]
                    except ValueError:
                        pass
                message = detail or f"看板返回 HTTP {status}"
                if status in (400, 404, 409, 413, 422):
                    raise Rejected(message)
                raise JobError(message)
            if image:
                return body, stamp
            data = json.loads(body)
            if not isinstance(data, dict):
                raise JobError("看板返回的数据格式不正确")
            return data
        except JobError:
            raise
        except (http.client.HTTPException, ValueError, OSError):
            raise JobError("无法确认看板响应，请核对本机网络与看板地址") from None

    async def get(self, path, **params):
        return await self.request("GET", "/api/v1/" + path, params=params)

    async def device(self, device):
        data = await self.request("GET", device_path(device))
        if not isinstance(data, dict) or data.get("id") != device:
            raise JobError("设备已变化，请重新获取设备列表")
        return data

    async def post(self, endpoint, **data):
        return await self.request(
            "POST",
            "/manage/" + endpoint,
            json=data,
            headers={
                "Origin": self.url,
                "X-Labtender": "manage",
            },
        )

    async def upload(self, device, filename, data, media=None):
        params = {"device": device}
        if media:
            params["media"] = media
        return await self.request(
            "POST",
            "/manage/jobs/upload",
            params=params,
            content=data,
            headers={
                "Origin": self.url,
                "X-Labtender": "manage",
                "Content-Type": "application/octet-stream",
                "X-Labtender-Filename": quote(filename, safe=""),
            },
        )
