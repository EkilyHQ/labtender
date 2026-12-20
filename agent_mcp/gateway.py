"""The dashboard owns MCP sessions, tool execution, uploads and print approval."""

import asyncio
import re
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response

from . import __version__
from .api import Dashboard, JobError
from .service import INSTRUCTIONS, Service
from .schemas import CHANGES
from .uploads import Uploads


@dataclass
class Connection:
    peer: tuple
    service: Service
    key: str | None = None


def failure(message):
    return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])


class Gateway:
    """Local transport only, independent of remote dashboard rights."""

    def __init__(self, app, can_manage, demo):
        self.app = app
        self.can_manage = can_manage
        self.demo = demo
        self.sessions = {}
        self.opening = ContextVar("opening")
        self.server = Server(
            "labtender-mcp", version=__version__, instructions=INSTRUCTIONS, lifespan=self.session
        )
        self.server.list_tools()(self.tools)
        self.server.call_tool(validate_input=False)(self.call)
        app.router.add_route("/mcp", self, methods=["POST", "GET", "DELETE"])
        app.router.add_route("/mcp/uploads", self, methods=["POST"])

    @asynccontextmanager
    async def run(self):
        self.uploads = Uploads()
        self.manager = StreamableHTTPSessionManager(
            self.server, max_sessions=32, session_idle_timeout=900, max_request_body_size=65536
        )
        async with self.manager.run():
            yield

    @asynccontextmanager
    async def session(self, server):
        # The SDK starts a separate task per successful initialization. Keep
        # the binding in that task even when subsequent HTTP requests overlap.
        connection = self.opening.get()
        try:
            yield connection.service
        finally:
            self.sessions.pop(connection.key, None)
            await connection.service.close()

    async def tools(self):
        ctx = self.server.request_context
        client = ctx.session.client_params.clientInfo
        # The pre-0.5 bridge rejects the entire queue-mode catalog if a tool
        # warns of destructive changes. Keep its existing queue/read tools usable.
        legacy = (ctx.lifespan_context.mode == "queue" and client.name == "labtender-bridge"
                  and re.fullmatch(r"0\.[0-4]\.[0-9]+", client.version))
        return [types.Tool(**spec) for spec in ctx.lifespan_context.tools()
                if not legacy or spec["name"] not in CHANGES]

    async def call(self, name, arguments):
        ctx = self.server.request_context
        caps = ctx.session.client_params.capabilities.elicitation
        forms = caps is not None and (caps.form is not None or caps.url is None)

        async def ask(message, schema):
            try:
                async with asyncio.timeout(115):
                    result = await ctx.session.elicit_form(
                        message, schema, related_request_id=ctx.request_id
                    )
            except Exception:
                raise JobError("未收到本次开印的有效确认，未发送任务") from None
            return result.content if result.action == "accept" else None

        try:
            result = await ctx.lifespan_context.call(name, arguments, ask if forms else None)
            return types.CallToolResult(**result)
        except JobError as exc:
            return failure(str(exc))
        except Exception:
            # Never expose dashboard credentials, stack traces or print tokens.
            return failure("无法确认操作结果，请只读核对看板状态，勿自动重试")

    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        headers = request.headers
        host = headers.get("host", "")
        mode = headers.get("x-labtender-mode", "read")
        session_id = headers.get("mcp-session-id")
        if (
            not request.client or request.client.host != "127.0.0.1"
            or scope["server"][0] not in ("127.0.0.1", "localhost")
            or host.split(":")[0].lower() not in ("127.0.0.1", "localhost")
            or any(k == "forwarded" or k.startswith("x-forwarded-") or k == "x-real-ip" for k in headers)
            or any(
                len(headers.getlist(k)) > 1
                for k in ("host", "origin", "mcp-session-id", "x-labtender-mode", "content-type")
            )
            or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", host)
            or headers.get("origin", "http://" + host) != "http://" + host
            or headers.get("sec-fetch-site") not in (None, "same-origin", "none")
            or mode not in ("read", "queue", "print")
        ):
            return await Response(status_code=403)(scope, receive, send)

        # All server requests are bound to the initiating POST stream. No
        # background GET stream, so idle sessions really do expire on a Pi.
        if request.method == "GET":
            return await Response(status_code=405, headers={"Allow": "POST, DELETE"})(scope, receive, send)

        # A client may request less authority. This header never adds rights to
        # a network / device that the dashboard would not already allow.
        management = getattr(self.app.state, "management", None)
        if mode != "read" and (self.demo or management is None or not self.can_manage(request)):
            return await Response(status_code=403)(scope, receive, send)
        peer = (request.client.host, tuple(scope["server"]), host.lower(), mode)
        if session_id is not None:
            connection = self.sessions.get(session_id)
            if not connection or connection.peer != peer:
                return await Response(status_code=404)(scope, receive, send)
            if scope["path"] == "/mcp/uploads":
                response = await self.uploads.receive(connection.service, request)
                return await response(scope, receive, send)
            return await self.manager.handle_request(scope, receive, send)

        if request.method != "POST" or scope["path"] != "/mcp":
            return await Response(status_code=400)(scope, receive, send)

        api = Dashboard(self.app, management, request)
        connection = Connection(peer, Service(api, mode, self.uploads))

        async def register(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                key = Headers(raw=message["headers"]).get("mcp-session-id")
                if key:
                    connection.key = key
                    self.sessions[key] = connection
            await send(message)

        token = self.opening.set(connection)
        try:
            await self.manager.handle_request(scope, receive, register)
        finally:
            self.opening.reset(token)
