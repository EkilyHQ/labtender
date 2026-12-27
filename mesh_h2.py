"""HTTP/2 for overlay control only. Uvicorn still owns all HTTP/1.1 traffic."""
import asyncio
import ssl

from hypercorn.app_wrappers import ASGIWrapper
from hypercorn.asyncio.tcp_server import TCPServer
from hypercorn.asyncio.worker_context import WorkerContext
from hypercorn.config import Config
from starlette.responses import Response

import studio_mesh
import studio_store


def allowed(scope):
    if scope["type"] != "http" or scope["http_version"] != "2" or scope["scheme"] != "https":
        return False
    path = scope["path"]
    if not path.startswith("/mesh/v1/"):
        return False
    if scope["method"] == "GET":
        return path == "/mesh/v1/hello"
    path = path[len("/mesh/v1"):]
    if route := studio_mesh.parse(path):
        path = route[1]
    return scope["method"] == "POST" and path == studio_store.RPC


class Negotiated(asyncio.Protocol):
    """Select once, after TLS, before the first byte goes to a parser."""

    def __init__(self, listener):
        self.listener = listener

    def connection_made(self, transport):
        srv = self.listener
        if srv.closed:
            transport.close()
            return
        if transport.get_extra_info("ssl_object").selected_alpn_protocol() == "h2":
            if len(srv.state.connections) >= srv.http1.limit_concurrency:
                transport.close()
                return
            protocol = asyncio.StreamReaderProtocol(asyncio.StreamReader(), srv.accept)
        else:
            protocol = srv.http1.http_protocol_class(config=srv.http1, server_state=srv.state, app_state={})
        transport.set_protocol(protocol)
        protocol.connection_made(transport)


class Listener:
    """One negotiated endpoint per listening generation.

    The asyncio stream adapter owns no socket or HTTP parsing. Bound connections
    and ASGI work with the same counters that Uvicorn uses on the other ports.
    """

    def __init__(self, incoming, http1, state):
        self.incoming = incoming
        self.http1, self.state = http1, state
        self.config = Config()
        self.config.keep_alive_timeout = http1.timeout_keep_alive
        self.config.read_timeout = 45
        self.config.h2_max_concurrent_streams = 16
        self.config.h2_max_header_list_size = 16384
        self.config.include_server_header = False
        self.closed = False
        self.active = {}

    def protocol(self):
        return Negotiated(self)

    def accept(self, reader, writer):
        self.state.connections.add(writer)
        task = asyncio.create_task(self.serve(reader, writer))
        self.active[writer] = task

    async def serve(self, reader, writer):
        context = WorkerContext(None)

        async def disconnected():
            # Hypercorn's idle timer belongs to a worker. Ending a connection
            # must wake only this timer, including after a peer reset.
            try:
                await writer.wait_closed()
            except OSError:
                pass
            await context.terminated.set()

        async def serve_request(scope, receive, send):
            async def connected(message):
                # After a client cut, the H2 frame writer has exited. A late
                # signed result must not wait forever on an undrainable body.
                if writer.is_closing() or reader.at_eof():
                    return
                try:
                    async with asyncio.timeout(self.config.read_timeout):
                        await send(message)
                except (ConnectionError, TimeoutError):
                    writer.close()

            await self.request(scope, receive, connected)

        watcher = asyncio.create_task(disconnected())
        try:
            await TCPServer(ASGIWrapper(serve_request), asyncio.get_running_loop(), self.config,
                            context, {}, reader, writer).run()
        except (ConnectionError, ssl.SSLError, TimeoutError):
            # TLS shutdown may race with the peer's last stream. Do not
            # suppress errors while the connection is still serving traffic.
            if not writer.is_closing():
                raise
        finally:
            self.state.connections.discard(writer)
            self.active.pop(writer, None)
            writer.close()
            await watcher

    async def request(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if self.closed or not allowed(scope):
            return await Response(status_code=403)(scope, receive, send)
        if len(self.state.tasks) >= self.http1.limit_concurrency:
            return await Response(status_code=503)(scope, receive, send)
        task = asyncio.current_task()
        self.state.tasks.add(task)
        try:
            # The same IP, pinned listener, membership and request checks as H1.
            return await self.incoming(scope, receive, send)
        finally:
            self.state.tasks.discard(task)

    def stop(self):
        self.closed = True
        for writer in list(self.active):
            writer.close()

    async def drain(self):
        # Close the sockets synchronously, then give handlers a chance to
        # finish. Don't interrupt a running consensus handler on a route change.
        if self.active:
            await asyncio.wait(tuple(self.active.values()), timeout=1.5)
