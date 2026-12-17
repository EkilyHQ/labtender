"""Small, dependency-free Streamable HTTP client for authorized Labtender hosts."""

import asyncio
import http.client
import ipaddress
import json
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

from . import __version__


class JobError(ValueError):
    """A safe error for the client; never forward HTTP bodies or file paths."""


class Expired(JobError):
    pass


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


VERSION = "2025-11-25"
MAX_REPLY = 8 * 1024**2


def messages(response):
    # The SDK replies either with JSON or with a finite SSE stream tied
    # to the POST. Never reconnect an interrupted stream automatically.
    mime = response.getheader("content-type", "").split(";")[0]
    if mime == "application/json":
        raw = response.read(MAX_REPLY + 1)
        if len(raw) <= MAX_REPLY:
            yield json.loads(raw)
        return
    if mime != "text/event-stream":
        raise JobError("看板没有返回 MCP 响应，请更新 Labtender 后重试")
    remaining = MAX_REPLY
    data = []
    while remaining > 0:
        line = response.readline(remaining + 1)
        if not line:
            return
        remaining -= len(line)
        line = line.rstrip(b"\r\n")
        if not line and data:
            yield json.loads(b"\n".join(data))
            data.clear()
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
    raise JobError("MCP 响应过大，请缩小查询范围")


def route_probe(url, **params):
    from urllib.parse import urlencode
    target = urlsplit(url)
    conn = http.client.HTTPConnection(target.hostname, target.port, timeout=1.5)
    try:
        conn.request("GET", "/mcp/route?" + urlencode(params))
        with conn.getresponse() as response:
            if response.status != 200:
                return {}
            value = json.loads(response.read(1025))
            return value if isinstance(value, dict) else {}
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return {}
    finally:
        conn.close()


LOCAL = "http://127.0.0.1:8080"


def prefer_local(url):
    if urlsplit(url).hostname in ("localhost", "127.0.0.1"):
        return False
    nonce = secrets.token_hex(16)
    node = route_probe(url, nonce=nonce).get("node")
    if not isinstance(node, str) or not re.fullmatch("[a-f0-9]{32}", node):
        return False
    proof = route_probe(LOCAL, nonce=nonce, node=node)
    local, tag = proof.get("node"), proof.get("tag")
    if (not isinstance(local, str) or node == local or not re.fullmatch("[a-f0-9]{32}", local)
            or not isinstance(tag, str) or not re.fullmatch("[a-f0-9]{64}", tag)):
        return False
    return route_probe(url, nonce=nonce, node=local, tag=tag).get("verified") == local


class Endpoint:
    """A single client connection. No local device APIs or print decisions."""

    def __init__(self, url):
        self.url = dashboard_url(url)
        self.sid = None
        self.mode = "read"
        self.catalog = {}

    @asynccontextmanager
    async def http(self, body=None, *, upload=None, timeout=45):
        target = urlsplit(self.url)
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=4)
        headers = {
            "Origin": self.url,
            "X-Labtender-Mode": self.mode,
            "Accept": "application/json, text/event-stream",
        }
        if self.sid:
            headers.update({"Mcp-Session-Id": self.sid, "MCP-Protocol-Version": VERSION})
        path = "/mcp"
        if upload:
            path += "/uploads"
            headers.update(upload)
        elif body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body, allow_nan=False, separators=(",", ":")).encode()

        def open_response():
            conn.connect()
            conn.sock.settimeout(timeout)
            conn.request("POST" if body is not None else "DELETE", path, body=body, headers=headers)
            return conn.getresponse()

        try:
            with await asyncio.to_thread(open_response) as response:
                status = response.status
                if status == 404 and self.sid:
                    self.sid = None
                    self.catalog.clear()
                    raise Expired("看板会话已结束，请重新预检，勿自动重发")
                if status == 403:
                    raise JobError("看板拒绝了连接，请核对受信网络和管理权限，或改用只读")
                if status in (404, 405):
                    raise JobError("此看板尚未提供 /mcp 服务，请核对地址并升级看板")
                if status == 409 and upload:
                    raise JobError("看板还有待处理的上传，请稍后再试")
                if status not in (200, 202, 204):
                    raise JobError(f"看板 MCP 请求失败（HTTP {status}）")
                yield response
        except JobError:
            raise
        except (http.client.HTTPException, OSError, ValueError, KeyError, TypeError, RecursionError):
            raise JobError("未收到有效的看板 MCP 响应，请检查网络和看板版本") from None
        finally:
            conn.close()

    async def notify(self, **data):
        async with self.http({"jsonrpc": "2.0", **data}, timeout=8) as response:
            if response.status != 202:
                raise JobError("看板未确认 MCP 消息")

    async def rpc(self, method, params, *, ask=None, timeout=45):
        key = secrets.token_hex(12)
        body = {"jsonrpc": "2.0", "id": key, "method": method, "params": params}
        async with self.http(body, timeout=timeout) as response:
            if method == "initialize":
                sid = response.getheader("Mcp-Session-Id", "")
                if not re.fullmatch(r"[a-zA-Z0-9_-]{16,128}", sid):
                    raise JobError("无效的 Labtender MCP 会话")
                self.sid = sid
            events = messages(response)
            while True:
                message = await asyncio.to_thread(next, events, None)
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    break
                if "method" in message:
                    if "id" not in message:
                        continue
                    if (
                        not ask
                        or message["method"] != "elicitation/create"
                        or type(message["id"]) not in (int, str)
                    ):
                        raise JobError("看板发出了不支持的交互请求，已停止")
                    answer = await ask(message["params"])
                    ask = None
                    await self.notify(id=message["id"], result=answer)
                elif (
                    message.get("id") == key
                    and "error" not in message
                    and isinstance(message.get("result"), dict)
                ):
                    return message["result"]
                else:
                    break
        raise JobError("看板 MCP 响应不完整，请核对看板状态")

    async def connect(self, mode, forms):
        # A lost initialize/initialized response can leave a partial handshake.
        if self.sid:
            await self.close()
        self.mode = mode
        hello = await self.rpc(
            "initialize",
            {
                "protocolVersion": VERSION,
                "clientInfo": {"name": "labtender-bridge", "version": __version__},
                "capabilities": {"elicitation": {"form": {}}} if forms else {},
            },
            timeout=7,
        )
        if (
            hello.get("protocolVersion") != VERSION
            or hello.get("serverInfo", {}).get("name") != "labtender-mcp"
        ):
            raise JobError("该地址不是兼容的 Labtender MCP 服务")
        await self.notify(method="notifications/initialized")
        await self.discover()

    async def discover(self):
        result = await self.rpc("tools/list", {}, timeout=7)
        tools = result.get("tools", [])
        if not isinstance(tools, list) or len(tools) > 100:
            raise JobError("看板工具列表无效")
        catalog = {}
        for spec in tools:
            name = spec.get("name")
            if not isinstance(name, str) or name == "configure_labtender" or name in catalog:
                raise JobError("看板工具名称无效")
            hints = spec.get("annotations", {})
            if self.mode == "read" and hints.get("readOnlyHint") is not True:
                raise JobError("看板工具权限与本机选择不符")
            queue_edit = self.mode == "queue" and name in {
                "remove_queue_item", "reorder_queue", "replace_queue_item", "move_queue_item"
            }
            if self.mode != "print" and (name == "start_job" or (hints.get("destructiveHint") and not queue_edit)):
                raise JobError("看板工具权限与本机选择不符")
            catalog[name] = spec
        if "list_devices" not in catalog:
            raise JobError("看板缺少 Labtender 工具")
        self.catalog = catalog

    async def upload(self, device, name, data, digest):
        if self.mode == "read" or not self.sid:
            raise JobError("当前连接不允许上传")
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Labtender-Device": device,
            "X-Labtender-Filename": quote(name, safe=""),
            "X-Labtender-Sha256": digest,
        }
        async with self.http(data, upload=headers, timeout=60) as response:
            reply = json.loads(await asyncio.to_thread(response.read, 1024))
            key = reply["upload_id"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{32}", key):
                raise JobError("看板返回的上传编号无效")
            return key

    async def close(self):
        if self.sid:
            try:
                async with self.http(timeout=2):
                    pass
            except JobError:
                pass
        self.sid = None
        self.catalog.clear()
