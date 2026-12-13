"""Small MCP stdio transport for the Pi bridge and client forms.

Keep the transport independent of the user's Python environment. Exercise it
against the official MCP SDK and the Codex app server before publishing.
"""

import asyncio
import json
import secrets
import sys

from . import __version__
from .bridge import INSTRUCTIONS
from .client import JobError

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_LINE = 1024 * 1024


def send(**message):
    text = json.dumps(
        {"jsonrpc": "2.0", **message}, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    )
    sys.stdout.buffer.write(text.encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


def error(request_id, code, message):
    send(id=request_id, error={"code": code, "message": message})


def failure(message):
    return {"isError": True, "content": [{"type": "text", "text": message}]}


class Session:
    def __init__(self, service):
        self.service = service
        self.version = None
        self.forms = False
        self.listed = None
        self.running = {}
        self.pending = {}
        self.lock = asyncio.Lock()

    async def ask(self, message, schema):
        # A server-generated request ID binds one answer to this form only.
        key = secrets.token_hex(16)
        reply = asyncio.get_running_loop().create_future()
        self.pending[key] = reply
        try:
            params = {"message": message, "requestedSchema": schema}
            if self.version == "2025-11-25":
                params["mode"] = "form"
            send(id=key, method="elicitation/create", params=params)
            try:
                result = await asyncio.wait_for(reply, 110)
            except asyncio.TimeoutError:
                raise JobError("表单超时，未确认操作，请重新核对") from None
            if isinstance(result, dict):
                if result.get("action") in ("cancel", "decline"):
                    return None
                if result.get("action") == "accept" and isinstance(result.get("content"), dict):
                    return result["content"]
            raise JobError("没有收到有效的客户端表单，未确认操作")
        finally:
            self.pending.pop(key, None)

    async def call(self, key, params):
        # Read incoming form responses and cancellation while this call waits.
        try:
            async with self.lock:
                name = params.get("name")
                result = await self.service.call(
                    name, params.get("arguments", {}), self.ask if self.forms else None
                )
                if name in ("configure_labtender", "list_devices") and self.listed is not None:
                    # A first tools/list may have happened while the Pi was offline.
                    tools = await self.service.tools(self.forms, busy=True)
                    if self.listed != {tool["name"] for tool in tools}:
                        self.listed = None
                        send(method="notifications/tools/list_changed")
                send(id=key, result=result)
        except JobError as exc:
            send(id=key, result=failure(str(exc)))
        except Exception:
            # Never put credentials, raw server bodies or local paths on stdout.
            send(id=key, result=failure("无法确认操作结果，请只读核对看板状态，勿自动重试"))

    async def dispatch(self, data):
        if not isinstance(data, dict) or data.get("jsonrpc") != "2.0":
            return error(None, -32600, "Invalid request")
        key, method, params = data.get("id"), data.get("method"), data.get("params", {})
        if "id" in data and type(key) not in (str, int):
            return error(None, -32600, "Invalid request id")
        if "method" not in data:
            future = self.pending.get(key)
            if future is not None and not future.done():
                future.set_result(data.get("result") if "error" not in data else None)
            return
        if "id" not in data:
            if method == "notifications/cancelled" and isinstance(params, dict):
                target = params.get("requestId")
                if type(target) in (str, int) and target in self.running:
                    self.running[target].cancel()
            return
        if not isinstance(params, dict):
            return error(key, -32602, "Invalid params")
        if method == "ping":
            return send(id=key, result={})
        if method == "initialize" and self.version is None:
            version, capabilities = params.get("protocolVersion"), params.get("capabilities")
            if not isinstance(version, str) or not isinstance(capabilities, dict):
                return error(key, -32602, "Invalid initialize params")
            self.version = version if version in VERSIONS else VERSIONS[0]
            elicitation = capabilities.get("elicitation")
            self.forms = isinstance(elicitation, dict) and (
                isinstance(elicitation.get("form"), dict)
                or "url" not in elicitation
                and "form" not in elicitation
            )
            return send(
                id=key,
                result={
                    "protocolVersion": self.version,
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "labtender-mcp", "version": __version__},
                    "instructions": INSTRUCTIONS,
                },
            )
        if not self.version:
            return error(key, -32002, "Not initialized")
        if method == "tools/list":
            try:
                tools = await self.service.tools(self.forms, self.lock.locked())
                self.listed = {tool["name"] for tool in tools}
                return send(id=key, result={"tools": tools})
            except Exception:
                return error(key, -32603, "无法获取看板工具，请核对连接")
        if method == "tools/call":
            if key in self.running or len(self.running) >= 32:
                return error(key, -32600, "Duplicate or too many requests")
            task = asyncio.create_task(self.call(key, params))
            self.running[key] = task
            task.add_done_callback(lambda _: self.running.pop(key, None))
            return
        error(key, -32601, "Method not found")

    async def serve(self):
        # File bytes stay out of stdio requests.
        while True:
            line = await asyncio.to_thread(sys.stdin.buffer.readline, MAX_LINE + 1)
            if not line or len(line) > MAX_LINE:
                break
            try:
                data = json.loads(line)
            except (ValueError, RecursionError):
                error(None, -32700, "Parse error")
                continue
            await self.dispatch(data)
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.service.close()


def run(service):
    async def main():
        await Session(service).serve()

    try:
        asyncio.run(main())
    except (BrokenPipeError, KeyboardInterrupt):
        pass
