"""Offline smoke test with two loopback-only nodes and the installed Windows runtime."""
import asyncio
import os
import socket
import tempfile
from pathlib import Path
from contextlib import ExitStack

os.environ["LABTENDER_DEMO"] = "1"
import httpx
import uvicorn
from fastapi import FastAPI
from admin import management, persist
from app import fixtures
import mesh


async def exercise():
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        machines = [mesh.Machine(f"m{index}", f"u{index}", f"127.0.0.{index}", f"Node {index}")
                    for index in (1, 2)]
        sockets = []
        rooms = []
        servers = []
        workers = []

        def endpoint(machine, other, node):
            store = tmp / machine.id
            store.mkdir()
            room = mesh.Mesh(store / "mesh.json", {"nodeId": node}, persist)
            rooms.append(room)
            room.update(machine, {other.id: other}, "Running")
            admin = management({"devices": [], "lan": "192.0.2.0/24"}, [], store,
                               8081, dashboard_access=lambda req: True, room=room)
            api = FastAPI()
            rows = [d | {"nodeId": node} for d in fixtures()]
            rows.append(dict(nodeId=node,id="climate",name="Climate",kind="generic",
                             online=True,panels=[],errors=[]))

            @api.get(mesh.OVERVIEW)
            async def overview():
                return {"devices": rows}

            @api.get("/api/v1/materials")
            async def materials():
                return {"nodeId": node, "items": []}

            async def dispatch(scope, receive, send):
                if scope["path"].startswith(mesh.PREFIX + "/"):
                    return await room.incoming(scope, receive, send, api, admin)
                return await admin(scope, receive, send)

            return dispatch

        for i, machine in enumerate(machines):
            sock = stack.enter_context(socket.socket(socket.AF_INET))
            sock.bind((machine.ip, mesh.PORT if i else 0))
            mesh.PORT = sock.getsockname()[1]
            sockets.append(sock)
            handler = endpoint(machine, machines[1-i], "ab"[i]*32)
            server = uvicorn.Server(uvicorn.Config(handler, lifespan="off", ws="none",
                                                   access_log=False, proxy_headers=False))
            servers.append(server)
            workers.append(asyncio.create_task(server.serve(sockets=[sock])))
        left, right = rooms

        async def wait_for(predicate, timeout=15):
            async with asyncio.timeout(timeout):
                while not predicate():
                    for task in workers:
                        if task.done():
                            task.result()
                            raise AssertionError("worker stopped early")
                    await asyncio.sleep(0.1)

        try:
            await wait_for(lambda: all(s.started for s in servers))
            async with httpx.AsyncClient(trust_env=False, timeout=6) as web:
                urls = [f"http://{m.ip}:{mesh.PORT}" for m in machines]

                async def edit(i, action):
                    data = {"action": action}
                    if action in ("pair","remove"):
                        found = rooms[i].status()["peers"][0]
                        data.update({k: found[k] for k in ("id","key","node")})
                    res = await web.post(urls[i]+"/manage/mesh", json=data,
                                         headers={"Origin":urls[i],"X-Labtender":"manage"})
                    res.raise_for_status()

                await edit(0,"enable")
                await edit(1,"enable")
                workers.extend([asyncio.create_task(r.run()) for r in rooms])
                await wait_for(lambda: all(r.found for r in rooms))
                await edit(0, "pair")
                assert not await left.pull("m2") and left.devices() == []
                await edit(1, "pair")
                await wait_for(lambda: all(len(r.devices()) == 5 for r in rooms))
                print("Both directions", [d["id"].split(":")[-1] for d in left.devices()])
                url = urls[0]+"/manage/mesh/peer/"+"b"*32
                data = (await web.get(url+"/api/v1/materials")).raise_for_status().json()
                assert data["nodeId"] == "b"*32
                assert (await web.get(url+"/manage/devices")).status_code == 404
                left.update(None, {})
                assert all(not d["online"] and not d["meshOnline"] for d in left.devices())
                left.update(machines[0],{"m2":machines[1]})
                await wait_for(lambda: left.connected("m2"))
                await edit(1, "remove")
                await wait_for(lambda: not left.devices())
                assert (await web.get(url+"/api/v1/materials")).status_code == 503
                print("Direct TCP pairing, proxy, drop, reconnect and revoke OK")
        finally:
            for task in workers[len(servers):]:
                task.cancel()
            for server in servers:
                server.should_exit = True
            await asyncio.gather(*workers, return_exceptions=True)


asyncio.run(exercise())
