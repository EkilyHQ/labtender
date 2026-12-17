"""Call the dashboard's existing routes in process, preserving the real LAN peer."""

import asyncio
import copy
import json
import re
from urllib.parse import quote

import httpx


class JobError(ValueError):
    """User-facing message without upload/confirmation tokens or HTTP internals."""


class Rejected(JobError):
    """An explicit refusal before submitting the physical operation."""


class TransferRejected(Rejected):
    """Only for the dashboard's explicit pre-publish failure response."""

    def __init__(self, stage, reason, detail):
        super().__init__(detail)
        self.stage, self.reason = stage, reason


def device_path(device: str) -> str:
    if not re.fullmatch(r"(?:@[0-9a-f]{32}:)?[A-Za-z0-9_-]{1,64}", device):
        raise JobError("请选择 list_devices 返回的设备 ID")
    return "/api/v1/devices/" + device


MAX_REPLY = 8 * 1024**2


class Dashboard:
    def __init__(self, public, management, request):
        self.owner = getattr(public.state, "mcp_identity", {}).get("nodeId") if hasattr(public, "state") else None
        self.prefix = ""
        host = request.headers["host"]
        self.url = "http://" + host
        destination = request.scope["server"]

        async def route(scope, receive, send):
            # Keep the client's original interface, Host and port. A loopback
            # self-request would accidentally confer local management access.
            target = management if scope["path"].startswith("/manage/") else public
            scope["server"] = destination
            # Local provenance only. Never accept an origin label from HTTP headers.
            scope["labtender.mcp"] = True
            await target(scope, receive, send)

        self.transport = httpx.ASGITransport(app=route, client=tuple(request.client))

    def bound(self, node):
        child = copy.copy(self)
        if node != self.owner:
            child.prefix = "/manage/mesh/peer/" + node + "/agent-v1"
        return child

    async def exchange(self, method, path, **kwargs):
        if self.prefix and path != "/api/v1/access":
            path = self.prefix + path
            kwargs["headers"] = {"Origin": self.url, "X-Labtender": "manage", **kwargs.get("headers", {})}
        async with httpx.AsyncClient(
            base_url=self.url, transport=self.transport, trust_env=False, follow_redirects=False
        ) as client:
            async with asyncio.timeout(175 if path.endswith("/start") else 45):
                response = await client.request(method, path, **kwargs)
            return response.status_code, response.content, response.headers.get("x-captured-at")

    async def request(self, method, path, *, image=False, **kwargs):
        try:
            status, body, stamp = await self.exchange(method, path, **kwargs)
            if len(body) > MAX_REPLY:
                raise JobError("看板响应过大，请缩小查询范围")
            if status == 403:
                raise Rejected("当前连接无权执行此操作，请检查看板地址、受信网络和管理权限")
            if not 200 <= status < 300:
                detail = ""
                if status in (400, 404, 408, 409, 413, 422, 502, 503):
                    try:
                        data = json.loads(body)
                    except ValueError:
                        data = None
                    if isinstance(data, dict) and isinstance(data.get("detail"), str):
                        if status != 502:
                            detail = data["detail"][:240]
                        # Never infer that no command was sent from a generic 502.
                        elif (method == "POST" and path == "/manage/reprint/start"
                              and data.get("code") == "transfer_failed" and data.get("sent") is False
                              and data.get("stage") in ("upload", "readback", "verify")
                              and data.get("reason") in ("expired", "timeout", "tls", "refused", "mismatch", "failed")):
                            raise TransferRejected(data["stage"], data["reason"], data["detail"][:240])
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
        except (httpx.HTTPError, ValueError, OSError, TimeoutError):
            raise JobError("无法确认看板响应，请核对看板状态") from None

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
