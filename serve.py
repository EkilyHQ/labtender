"""One event loop for the public and management sockets."""

import os
import re
import socket
import mesh
import lan_mesh
import software_update
import replication
import uvicorn
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from app import app, config, demo, printers, home, can_manage, identity, directory, history, room
from app import mcp, healthy
from admin import management, persist


# Only Vite's content-addressed build files can survive a dashboard reload.
# HTML, API responses, MCP downloads and user files keep their no-store policy.
ASSET = re.compile(r"/assets/[\w.-]+-[\w-]{8}\.(?:js|css|wasm)", re.ASCII)
LIST = re.compile(
    r"(?:/manage/mesh/peer/[a-f0-9]{32})?/api/v1/(?:overview|files|materials|print-history|print-timeline|studio-report)"
    r"|/manage/(?:nodes|compute/center|chat)"
)


def browser_transport(handler):
    compressed = GZipMiddleware(handler, minimum_size=1024, compresslevel=3)

    async def serve(scope, receive, send):
        if scope["type"] != "http" or mesh.TUNNEL in scope or scope.get("labtender.mcp"):
            return await handler(scope, receive, send)
        path = scope["path"]
        if scope["method"] != "GET":
            if scope["method"] == "POST" and path in ("/manage/dataset/list", "/manage/bed/list"):
                return await compressed(scope, receive, send)
            return await handler(scope, receive, send)
        if ASSET.fullmatch(path):
            async def cache(message):
                if message["type"] == "http.response.start" and message["status"] == 200:
                    MutableHeaders(scope=message)["Cache-Control"] = "private, max-age=31536000, immutable"
                await send(message)
            return await compressed(scope, receive, cache)
        if LIST.fullmatch(path):
            return await compressed(scope, receive, send)
        return await handler(scope, receive, send)
    return serve


def main(on_server=None):
    port = int(os.environ.get("LABTENDER_ADMIN_PORT", "8081"))
    public = int(os.environ.get("LABTENDER_PORT", "8080"))
    if public == port:
        raise ValueError("Separate listener ports required")
    if demo:
        config.update(lan="192.168.1.0/24", devices=[], lan_management=True)
    admin = management(
        config,
        printers,
        home,
        port,
        demo,
        dashboard_access=can_manage,
        identity=identity,
        directory=directory,
        history=history,
        room=room,
    )

    app.state.recovery = admin.state.recovery
    app.state.dashboard_port = public

    app.state.management = admin

    platform = None if demo or (port, public) != (8081, 8080) else software_update.installed_platform(app.version)
    updates = app.state.updates = software_update.Updates(
        app.version, platform, home, persist, lambda: software_update.busy(admin.state, mcp, healthy),
        private=port,
    )
    updates.install(admin)
    admin.state.compute_paused = lambda: (
        updates.switching or not healthy() or bool(getattr(getattr(mcp, "uploads", None), "pending", None))
    )
    if not demo:
        admin.state.replication = replication.Replication(room, home, history, updates, config)
        room.replication.install(admin)

    async def route(scope, receive, send):
        return await updates.dispatch(scope, receive, send, browser)

    async def dispatch(scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(mesh.PREFIX + "/"):
            return await room.incoming(scope, receive, send, app, admin)
        if scope["type"] == "http":
            downstream = send
            async def send(message):
                valid = scope.get("labtender.tail.valid")
                if valid and not valid():
                    raise OSError("Dashboard connection no longer authorized")
                await downstream(message)
        is_admin = scope["type"] == "http" and (
            scope["server"] == ("127.0.0.1", port)
            or scope["path"].startswith("/manage/")
        )
        await (admin if is_admin else app)(scope, receive, send)

    browser = browser_transport(dispatch)
    if not demo:
        room.direct = lan_mesh.Direct(room, config, route)

    with socket.socket() as dashboard, socket.socket() as private:
        for sock, addr in [
            (dashboard, ("127.0.0.1" if demo else "0.0.0.0", public)),
            (private, ("127.0.0.1", port)),
        ]:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR, 1)
            sock.bind(addr)
        server = uvicorn.Server(
            uvicorn.Config(
                route,
                proxy_headers=False,
                access_log=False,
                ws="none",
                timeout_graceful_shutdown=12,
            )
        )
        app.state.stopping = lambda: server.should_exit
        if on_server:
            on_server(server)
        server.run(sockets=[dashboard, private])


if __name__ == "__main__":
    main()
