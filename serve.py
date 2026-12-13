"""One event loop for the public and management sockets."""

import os
import socket
import uvicorn

from app import app, config, demo, printers, home, can_manage, identity, directory, history
from admin import management


def main():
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
    )

    app.state.recovery = admin.state.recovery
    app.state.dashboard_port = public

    app.state.management = admin

    async def route(scope, receive, send):
        is_admin = scope["type"] == "http" and (
            scope["server"] == ("127.0.0.1", port)
            or scope["path"].startswith("/manage/")
        )
        await (admin if is_admin else app)(scope, receive, send)

    with socket.socket() as dashboard, socket.socket() as private:
        for sock, addr in [
            (dashboard, ("127.0.0.1" if demo else "0.0.0.0", public)),
            (private, ("127.0.0.1", port)),
        ]:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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
        server.run(sockets=[dashboard, private])


if __name__ == "__main__":
    main()
