"""Synthetic ASGI worker. Only loopback sockets and a private in-memory home."""

import asyncio, base64, hashlib, io, json, os, sys, time, traceback
from pathlib import Path

root = Path.cwd().resolve()
if (
    not __debug__
    or (root / ".qa").read_text() != "studio-drill"
    or Path.home().resolve() != root / "data"
    or not sys.flags.isolated
):
    raise RuntimeError("Requires a disposable test installation")
sys.path.insert(0, str(root))

import httpx


def restricted(event, args):
    if event in ("socket.bind", "socket.connect", "socket.sendto"):
        addr = args[-1]
        if isinstance(addr, tuple) and addr[0] not in ("127.0.0.1", "::1"):
            raise AssertionError("Non-loopback network access disallowed")


sys.addaudithook(restricted)
me = sys.argv[1]
source = me == "a"
sim = json.loads((root / "fixture.json").read_bytes())
lan = me in "ab"
serials = sim["serials"] if lan else {}
assert source or all("code" not in identity for identity in serials.values())
assert all("key" not in identity for identity in serials.values())
home = root / "data/.config/labtender"
home.mkdir(mode=0o700, parents=True, exist_ok=True)
if not (home / "config.json").exists():
    (home / "config.json").write_text(
        json.dumps(dict(lan="192.0.2.0/24", devices=[], lan_management=False, interface="test0"))
    )
(home / "printer.cer").write_text(sim["ca"])
import app as api, mesh, admin, nodes, printers, jobs, studio_plans, shared_devices

room = api.room
api.identity.update(nodes.initialize(home / "node.json", admin.persist))
api.identity["name"] = {
    "a": "模拟源机",
    "b": "模拟备机",
    "c": "异地查看端",
    "d": "独立创建机",
    "e": "新成员",
    "f": "未授权成员",
}[me]
admin.persist(home / "node.json", api.identity)
hereKey = api.identity["nodeId"]
management = admin.management(
    api.config,
    api.printers,
    home,
    8081,
    False,
    dashboard_access=api.can_manage,
    identity=api.identity,
    directory=api.directory,
    history=api.history,
    room=room,
)
import software_update

api.app.state.updates = software_update.Updates(api.app.version, None, home, admin.persist, lambda: False)
api.app.state.updates.install(management)
api.app.state.management = management
api.app.state.recovery = management.state.recovery
api.app.state.dashboard_port = 8080
c = room.center
db = c.history
hosts = {k: mesh.Machine(k, str(i), f"100.64.0.{i}", k.upper() + "-test") for i, k in enumerate("abcdef", 1)}
peers = ""
glitch = ""
hold_at = None
held_exchanges = 0
failures = {}
pending = {}
next_rpc = 0


def b64(x):
    return base64.b64encode(x).decode()


def decode(x):
    return base64.b64decode(x)


def digest(x):
    return hashlib.sha256(x).hexdigest()


def reply(**body):
    sys.stdout.write(json.dumps(body, ensure_ascii=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()


class Transport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        global next_rpc
        dest = next((k for k, m in hosts.items() if m.ip == request.url.host and k in peers), None)
        if not dest:
            raise httpx.ConnectError("Test partition")
        next_rpc += 1
        seq = next_rpc
        future = pending[seq] = asyncio.get_running_loop().create_future()
        try:
            raw = await request.aread()
            reply(
                out=seq,
                dest=dest,
                url=str(request.url),
                method=request.method,
                headers=list(request.headers.multi_items()),
                data=b64(raw),
            )
            result = await asyncio.wait_for(future, 25)
            if "network" in result:
                raise httpx.ConnectError("Test partition")
            if glitch and request.method == "GET" and request.url.path.endswith(mesh.OVERVIEW):
                failures[glitch] = failures.get(glitch, 0) + 1
                if glitch == "502":
                    return httpx.Response(502, content=b"Test bad gateway")
                if glitch == "timeout":
                    raise httpx.ReadTimeout("Test lost overview", request=request)
                if glitch == "late":
                    net("c")
                    await asyncio.sleep(0.1)
            return httpx.Response(
                result["status"], headers=result["headers"], stream=httpx.ByteStream(decode(result["data"]))
            )
        finally:
            pending.pop(seq, None)


room.transport = Transport()


def net(visible):
    global peers
    peers = visible
    room.update(hosts[me], {k: hosts[k] for k in peers if k != me})
    return sorted(room.links)


def sample():
    started = time.monotonic()
    rows = []
    for device in api.printers:
        row = device.snapshot()
        row.update(nodes.source(api.identity))
        row.update(canReprint=True)
        try:
            q = db.print_queues([row["id"]])
            row["printQueue"] = q.get(row["id"], dict(revision=0, items=[]))
        except ValueError:
            row["queueError"] = True
        rows.append(row)
    api.sample = api.Collected(started, system={}, timestamp=time.time(), devices=rows, demo=False)
    api.last_tick = time.monotonic()


async def incoming(request):
    global held_exchanges
    if request["src"] not in peers:
        return dict(network=True)
    # Keep the old sender one decision behind until its *outgoing* vote
    # obtains certified history. The mesh prefix and an optional signed
    # route precede the RPC on the wire. Overview traffic stays usable.
    if (hold_at is not None and request["method"] == "POST"
            and httpx.URL(request["url"]).path.endswith(mesh.studio_store.RPC)
            and c.state and c.state.slot == hold_at):
        held_exchanges += 1
        return dict(network=True)

    async def dispatch(scope, receive, send):
        await room.incoming(scope, receive, send, api.app, management)

    sample()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dispatch, client=(hosts[request["src"]].ip, 51234)), trust_env=False
    ) as client:
        async with client.stream(
            request["method"], request["url"], headers=request["headers"], content=decode(request["data"])
        ) as resp:
            return dict(
                status=resp.status_code,
                headers=list(resp.headers.multi_items()),
                data=b64(b"".join([x async for x in resp.aiter_raw()])),
            )


async def call(path, data=None, status=200, binary=False):
    sample()
    manage = path.startswith("/manage/")
    local = "http://127.0.0.1:" + ("8081" if manage else "8080")
    async with httpx.AsyncClient(
        base_url=local,
        headers={"origin": local, "x-labtender": "manage"},
        trust_env=False,
        transport=httpx.ASGITransport(app=management if manage else api.app, client=("127.0.0.1", 51334)),
    ) as client:
        resp = await (client.get(path) if data is None else client.post(path, json=data))
        if resp.status_code != status:
            raise AssertionError(
                (
                    path.split("?")[0],
                    resp.status_code,
                    resp.text[:160] if resp.status_code >= 400 else "expected rejection",
                )
            )
        if binary:
            return digest(resp.content)
        return resp.json()


async def member(action, **fields):
    status = room.workspace.status()
    data = {k: status[k] for k in ("group", "version") if k in status}
    if action == "create":
        fields["fingerprint"] = status["local"]["fingerprint"]
    return await call("/manage/workspace", dict(data, action=action) | fields)


def start(p):
    # Route only the simulator IP to a private ephemeral TLS server. Leave
    # the adapter, CA policy, pin check, MQTT negotiation and decoding intact.
    (serial,) = [s for s, v in serials.items() if v["ip"] == p.host]
    assert p.client.serial == serial
    p.client.connect_async("127.0.0.1", serials[serial]["port"], 30, bind_address="127.0.0.1")
    p.client.loop_start()


printers.Printer.start = start


def enable_lan():
    r = c.devices.recovery
    r.address = lambda: "192.0.2.2" if lan else None
    r.local = lambda: {"192.0.2.2"} if lan else set()
    c.devices.announcements.read = lambda *args: {s: {v["ip"]} for s, v in serials.items()}


async def add(count):
    assert source
    for i, (serial, secret) in enumerate(list(serials.items())[:count]):
        key = "test" if not i else "extra" + str(i)
        if any(r["id"] == key for r in api.config["devices"]):
            continue
        row = dict(
            id=key,
            name="A1 · " + str(i + 1),
            model="A1",
            host=secret["ip"],
            serial=serial,
            code=secret["code"],
            templateId="bambu-a1",
            enabled=True,
        )
        api.config["devices"].append(row)
        admin.persist(home / "config.json", api.config)
        device = api.load_devices(dict(api.config, devices=[row]), home)[0]
        api.printers.append(device)
        start(device)
    for _ in range(150):
        if all(p.snapshot()["online"] for p in api.printers):
            break
        await asyncio.sleep(0.08)
    assert all(p.connected and p.client.verified and p.snapshot()["online"] for p in api.printers)
    return [shared_devices.fingerprint(r) for r in api.config["devices"]]


start_time = int(time.time()) - 1800


def goods():
    return dict(
        items=[
            dict(
                id=s * 24,
                name="PLA Basic",
                model="A1",
                device="A1 · 1",
                identified=True,
                deviceId="test",
                slot="A" + str(i + 1),
                loaded=True,
                lastSeen=start_time + 980,
                type="PLA",
                remaining=82 - i * 13,
                color=["2E64B5", "F07E3C"][i],
                colorName=["湖蓝", "橘橙"][i],
                profile="GFA00",
                remainingAt=start_time + 980,
                remainingSupported=True,
            )
            for i, s in enumerate("ab")
        ],
        ribbons=[],
    )


def seed():
    assert source
    from PIL import Image
    import bed_check
    # One strictly private capture and one shared, labelled photograph.
    # A card and picture use the historical author of that same run.
    photos = c.reprints.photos
    for shared, color in ((False, "#9d8450"), (True, "#3176b9")):
        pixels = io.BytesIO()
        Image.new("RGB", (96, 64), color=color).save(pixels, "JPEG")
        photo = bed_check.jpeg(pixels.getvalue())
        if shared:
            api.config["devices"][0].update(bed_photo_policy=bed_check.POLICY, bed_photo_opt_in="now")
        frame = bed_check.Check(0, image=photo, captured=time.time())
        photos.add("test", frame, "clear", "web", "manual", None, None)
    assert len(photos.catalog(shared=True)["items"]) == 1
    room.chat.publish("studio", "归档测试", image=base64.b64encode(photo).decode(),
                      card=dict(type="task", node=hereKey, device="test", key="1", label="初次打样"))
    obj = jobs.Archive(io.BytesIO((root / "slice.3mf").read_bytes()), "Fixture.gcode.3mf", 2)
    for n in range(3):
        db.edit_queue("test", n, add=dict(record=None, task="Fixture", plate=2, seconds=1609), upload=obj)
    for i in range(25):
        event = dict(
            device="test",
            printer="A1 · 1",
            task="Fixture" if i in (0, 24) else f"试验记录 {i + 1}",
            identity=str(i + 10000),
            state="RUNNING",
            first=start_time + i * 30,
            seen=start_time + i * 30,
            progress=85,
            layer=2,
            layers=3,
            errors=[],
        )
        db.record([event])
        if i in (0, 24):
            db.attach(db.connection().execute("SELECT max(id) FROM prints").fetchone()[0], "test", obj)
        db.record([event | dict(state="CANCELLED" if i == 0 else "FINISH", seen=start_time + i * 30 + 10)])
    values = [
        (b"solid fixture\nendsolid", "plate.stl", "[1]"),
        (b"hello-lab" * 40000, "notes.txt", "[]"),
        (b"retired-file", "retired.txt", "[]"),
    ]
    conn = db.connection()
    for i, (raw, name, plates) in enumerate(values):
        sha = digest(raw)
        conn.execute("INSERT INTO slice_files VALUES(?,?)", (sha, raw))
        conn.execute("INSERT INTO model_projects VALUES(?,?,?,?,?)", (sha, name, "STL", plates, time.time()))
        if i == 2:
            conn.execute("INSERT INTO file_info VALUES(?,'',?)", (sha, int(time.time())))
    conn.commit()
    return sorted([digest(d) for d, _, _ in values] + [obj.info["sha256"], digest(photo)])


def leaks():
    canaries = [v["code"].encode() for v in serials.values() if "code" in v]
    if c.ready():
        for key in c.state.devices:
            if profile := c.devices.profile(key, quarantined=True):
                canaries.append(profile["row"]["code"].encode())
    return any(x in p.read_bytes() for p in c.root.rglob("*") if p.is_file() for x in canaries)


def state():
    return dict(
        connected=[k for k in room.links if room.connected(k)],
        utc=round(time.time(), 2),
        me=me,
        pid=os.getpid(),
        ready=c.ready(),
        slot=c.state.slot if c.state else -1,
        head=c.state.head if c.state else None,
        held=held_exchanges,
        clean=bool(c.clean()) if c.state else False,
        links=len(room.links),
        peers=len(room.workspace.log.active) if room.workspace.log else 0,
        voters=[c.log.cards[w]["node"] for w in c.state.voters] if c.state else [],
        placement=c.placement.status() if c.ready() else None,
        index=c.journal.events.digest() if c.ready() else None,
        streams=bool(c.ready() and c.state.streams),
        members=len(c.state.joined) if c.state else 0,
        majority=len(c.state.voters) // 2 + 1 if c.state else 0,
        profiles=len(c.state.devices) if c.state else 0,
        paths=len(c.devices.dynamic),
        local=len(api.config["devices"]),
        ids=[p.info["id"] for p in api.printers],
        signed=bool(c.me),
        problem=c.problem,
    )


async def info(key):
    board = await call("/manage/studio/tasks")
    overview = await call("/api/v1/overview")
    details = next(d for d in board["devices"] if d["physical"] == key)
    assert len(board["devices"]) == 3 and all(d["migrated"] for d in board["devices"])
    plans = sorted(d["planId"] for d in board["devices"])
    assert len(set(plans)) == 3
    uids = [row["taskId"] for row in details["items"]]
    health = await call("/manage/studio/health")
    url = "/manage/studio/history?physical=" + key + "&device=test"
    index = await call(url)
    second = await call(url + "&before=" + str(index["items"][-1]["id"])) if index["items"] else {"items": []}
    material = await call("/api/v1/materials")
    audit = await call("/manage/studio/migration")
    listing = await c.reprints.photos.dataset.index(first=True)
    photos = [(s["node"], r) for s in listing["sources"] for r in s["items"] if r["shared"]]
    assert len(photos) == 1 and photos[0][1]["label"] == "clear"
    assert source or all(r["shared"] for s in listing["sources"] for r in s["items"])
    node, frame = photos[0]
    picture = await call("/manage/dataset/image", dict(node=node, id=frame["id"]), binary=True)
    messages = await call("/manage/chat?channel=studio")
    cards = [r for r in messages["items"] if r["text"] == "归档测试"]
    assert len(cards) == 1 and cards[0]["node"] == node and cards[0]["card"]["key"] == "1", cards
    attachment = await call(f'/manage/chat/image/{cards[0]["seq"]}?epoch={messages["epoch"]}', binary=True)
    assert frame["sha256"] == picture == attachment
    assert audit["counts"]["sample"] == 1 and audit["history"] == 25 and not audit["missing"]
    timeline = await call("/api/v1/print-timeline?days=7")
    digests = []
    for sha in c.content.entries():
        content = await c.content.read(sha)
        assert digest(content) == sha
        digests.append(sha)
    devices = [d for d in overview["devices"] if not d.get("alternateOf")]
    selected = next(d for d in devices if d.get("studioPhysical") == key)
    return dict(
        **state(),
        photo=picture,
        card=cards[0]["card"],
        clues={
            "q": room.quality,
            "conn": [
                [d["id"], d.get("meshVia"), d.get("connection"), d.get("meshOnline"), d.get("online")]
                for d in devices
            ],
        },
        live=sum(bool(d.get("online")) for d in devices),
        count=len(devices),
        plans=plans,
        locked=selected.get("studioPending"),
        covered=key in timeline.get("covered", []),
        incomplete=index.get("partial"),
        armed=sum(bool(d.get("canReprint")) for d in devices),
        failures=failures.copy(),
        unique=len(set(d.get("studioPhysical") for d in devices)),
        selected=selected["id"],
        updated=selected.get("updated"),
        stored=selected.get("snapshotAt"),
        temps=selected.get("temperatures"),
        source=selected.get("nodeId"),
        hashes=sorted(digests),
        pending=details["pending"],
        order=uids,
        revision=details["revision"],
        loaded=sum(bool(d["unlocked"]) for d in health["profiles"]),
        readOnly=board["readOnly"],
        leak=leaks(),
        missing=health["replicas"]["missing"],
        trash=len(c.catalog.organization({})["trash"]),
        report=len(c.catalog.reports().rows),
        history=[len(index["items"]), len(second["items"])],
        historyIDs=[r["id"] for r in index["items"] + second["items"]],
        rolls=[row["id"] for row in material["items"]],
        node=hereKey,
        hasCredential=any("code" in r for r in api.config["devices"]),
    )


async def web():
    assert me == "c" and not source
    import uvicorn, socket
    from starlette.responses import Response

    async def readonly(scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or not scope["path"].startswith(("/api/v1/", "/manage/"))
        ):
            return await Response(status_code=403)(scope, receive, send)
        sample()
        route = management if scope["path"].startswith("/manage/") else api.app
        return await route(scope, receive, send)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    s = uvicorn.Server(
        uvicorn.Config(readonly, log_level="error", lifespan="off", proxy_headers=False, access_log=False)
    )

    async def refresh():
        while True:
            sample()
            await asyncio.sleep(0.65)

    task = asyncio.create_task(s.serve(sockets=[sock]))
    asyncio.create_task(refresh())
    for i in range(50):
        if s.started:
            return "http://127.0.0.1:" + str(port)
        if task.done():
            task.result()
        await asyncio.sleep(0.1)
    raise AssertionError("dashboard startup")


async def handle(job):
    global runner, glitch, hold_at
    op = job["action"]
    if op == "net":
        return net(job["visible"])
    if op == "glitch":
        assert me == "c"
        glitch = job["kind"]
        return failures
    if op == "hold-inbound":
        assert me == "a" and hold_at is None
        hold_at = c.state.slot
        return hold_at
    if op == "check-partition":
        assert me == "b"
        sender = next(w for w in c.state.voters if c.log.cards[w]["node"] == job["node"])
        return await c.call(sender, "probe", {}) is None
    if op == "drop-final":
        assert me == "c"
        from unittest.mock import patch

        dropped = []
        original = c.broadcast

        async def drop(message):
            if message["decision"]["value"]["kind"] == "domains":
                dropped.append(message["position"][0] + 1)
                return
            await original(message)

        with patch.object(c, "broadcast", drop):
            await handle(dict(job, action="domains"))
        assert len(dropped) == 1
        return dropped[0]
    if op == "cold-audit":
        for cycle in range(4):
            try:
                return await call("/manage/studio/audit", dict(verify=True))
            except AssertionError:
                if cycle == 3:
                    raise
                await asyncio.sleep(0.5)
    if op == "domains":
        return await call(
            "/manage/studio/domains",
            dict(
                version=c.log.version,
                epoch=c.state.epoch,
                revision=c.state.domain_revision,
                domains=job["assignment"],
            ),
        )
    if op == "survey":
        await c.content.audit_peers(c.content.entries())
        return c.content.diagnostics()["replicas"]
    if op == "web":
        return await web()
    if op == "state":
        return state()
    if op == "pull":
        net(peers)
        return await asyncio.gather(*(room.pull(pk) for pk in list(room.links)))
    if op == "status":
        return room.workspace.status()
    if op == "create":
        return await member("create", share=studio_plans.SCOPE)
    if op == "invite":
        card = await member("inspect", code=job["code"])
        return (await member("invite", code=job["code"], fingerprint=card["fingerprint"]))["ticket"]
    if op == "join":
        data = await member("preview", code=job["ticket"])
        share = dict(share=studio_plans.SCOPE) if job.get("agree", True) else {}
        return await member("join", code=job["ticket"], group=data["group"], version=data["version"], **share)
    if op == "remove":
        return await member("remove", node=job["node"], fingerprint=job["fingerprint"])
    if op == "council":
        return await call(
            "/manage/studio/voters", dict(nodes=job["nodes"], version=c.log.version, epoch=c.state.epoch)
        )
    if op == "sync":
        await c.sync()
        return state()
    if op == "add":
        return await add(job["count"])
    if op == "seed":
        return seed()
    if op == "devices":
        await c.devices.tick()
        return state()
    if op == "probe":
        return c.diagnostics()
    if op == "save":
        c.catalog.retry_at = 0
        await c.catalog.tick()
        return len(c.state.records)
    if op == "check":
        deadline = time.monotonic()+55
        while True:
            await c.content.tick()
            result=c.content.diagnostics()
            if not result["replicas"]["missing"] or time.monotonic()>=deadline:
                return result
            await asyncio.sleep(1)
    if op == "recovery":
        if runner.done():
            runner.result()
        return c.content.diagnostics()["replicas"]
    if op == "uncertain":
        assert source and me == "a" and str(home).startswith(str(root) + os.sep)
        import reprint
        from unittest.mock import patch
        from PIL import Image

        p = api.printers[0]
        assert p.client._host == "127.0.0.1" and p.client._port == serials[p.client.serial]["port"]
        raw = io.BytesIO()
        Image.new("RGB", (320, 240), (120, 140, 150)).save(raw, "JPEG")

        async def capture():
            return raw.getvalue(), time.time()

        def serve(printer, obj, **kwargs):
            assert printer is p
            name = "Fixture-Rabcdeff01234-" + obj.info["sha256"][:8] + ".gcode.3mf"
            return name, "file:///sdcard/" + name

        with (
            patch.object(p.camera, "fresh", side_effect=capture),
            patch.object(p, "photo_light", return_value=False),
            patch.object(reprint, "transfer", serve),
        ):
            queue = c.history.queue_details(p.info["id"])
            assert queue["revision"] > 3 and queue["items"][0]["id"] > 3
            prep = await c.reprints.prepare(p.info["id"], entry=queue["items"][0]["id"])
            assert prep.get("token"), prep.get("reasons")
            checked = await c.reprints.check_bed(prep["token"])
            result = await c.reprints.start(prep["token"], [0, 2], checked["check"])
        assert result["status"] == "uncertain"
        return dict(status=result["status"])
    if op == "active_name":
        row = c.state.plans[job["key"]]["active"]
        assert me == "b" and row and row["state"] == "uncertain"
        return row["name"]
    if op == "confirm":
        assert me == "b"
        printer = c.devices.dynamic[job["key"]]
        for _ in range(80):
            with printer.lock:
                if printer.data.get("subtask_name") == job["name"]:
                    break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("Missing report")
        await c.tasks.reconcile()
        await c.tasks.reconcile()
        plan = c.state.plans[job["key"]]
        return dict(pending=bool(plan["active"]), waiting=len(plan["items"]))
    if op == "rotate":
        assert me == "b"
        for key, desc in list(c.state.devices.items()):
            prior = c.devices.profile(key, quarantined=True)
            assert desc["rotate"] and key not in c.devices.dynamic
            new = job["codes"][prior["row"]["serial"]]
            assert new != prior["row"]["code"]
            await call("/manage/studio/rotate", dict(physical=key, revision=desc["revision"], code=new))
        return len(c.state.devices)
    if op == "startup":
        assert "runner" not in globals()
        runner = asyncio.create_task(c.run())
        return True
    if op == "startup-state":
        if runner.done():
            runner.result()
        return state()
    if op == "bulk":
        path = "/manage/studio/tasks"
        original = c.state.slot
        reviews = (await call(path, dict(action="preview-all")))["plans"]
        assert len(reviews) == 3 and all(r["snapshot"] and not r["waiting"] for r in reviews)
        plans = [dict(physical=r["physical"], snapshot=r["snapshot"],
                      order=[i["taskId"] for s in r["sources"] for i in s["items"]]) for r in reviews]
        req = dict(confirmed=True, action="migrate-all", plans=plans)
        reply = await call(path, req)
        assert c.state.slot == original + 1 and reply == await call(path, req)
        assert len({p["planId"] for p in reply["plans"].values()}) == 3
        assert not c.state.attempts and len(c.state.tasks) == 3
        result = next(r for r in plans if r["physical"] == job["key"])
        assert len(set(result["order"])) == len(result["order"]) == 3
        return result["order"]
    if op == "local-write":
        import secrets
        from unittest.mock import AsyncMock, patch
        assert me == "c" and not c.can_edit()
        old = c.journal.position()
        uid = secrets.token_hex(16)
        ref = await c.content.save(b"isolated model " + uid.encode())
        options = dict(id=uid, action="create", kind="draft", name="part.stl", input=ref,
                       target=None, version="test", attachments=[], parameters={})
        with patch.object(c.journal, "propose", new=AsyncMock(side_effect=AssertionError("vote"))) as votes:
            await c.submit("compute", options)
            assert c.work.get(uid)["status"] == "saved"
            votes.assert_not_awaited()
        assert c.journal.position() == old and not c.state.attempts
        return dict(id=uid, sha=ref["sha"])
    if op == "get-draft":
        entry = c.work.get(job["uid"])
        if entry:
            raw = await c.content.read(entry["input"]["sha"])
            return dict(sha=hashlib.sha256(raw).hexdigest(), phase=entry["status"])
        return
    if op == "migrate":
        path = "/manage/studio/tasks"
        key = job["key"]
        preview = await call(path, dict(action="preview", physical=key))
        assert preview["snapshot"] and not preview.get("waiting"), ("incomplete inventory", preview.get("waiting"))
        assert all(not row["pending"] and not row["missing"] for row in preview["sources"])
        order = [r["taskId"] for row in preview["sources"] for r in row["items"]]
        assert len(set(order)) == len(order) == job["expected"]
        await call(
            path, dict(action="migrate", physical=key, order=order, snapshot=preview["snapshot"], confirmed=True)
        )
        return order
    if op == "info":
        return await info(job["key"])
    if op in ("editable", "plan", "reorder", "readback"):
        key = job["key"]
        board = await call("/manage/studio/tasks")
        plan = next(d for d in board["devices"] if d["physical"] == key)
        if op == "editable":
            if runner.done():
                runner.result()
            return dict(editable=not board["readOnly"], pending=plan["pending"], revision=plan["revision"])

        def summary(queue):
            return dict(revision=queue["revision"], order=[r["taskId"] for r in queue["items"]])

        if op == "plan":
            return summary(plan)
        if op == "readback":
            receipt = await call("/manage/studio/operations/" + job["op"] + "?physical=" + key)
            return summary(receipt["queue"])
        assert me == "c" and not board["readOnly"] and not plan["pending"]
        mapping = {r["taskId"]: r["id"] for r in plan["items"]}
        body = dict(action="reordered", physical=key, revision=plan["revision"], op=job["op"],
                    entries=[mapping[k] for k in job["order"]])
        path = "/manage/studio/tasks"
        result = await call(path, body)
        assert await call(path, body) == result
        import secrets
        await call(path, dict(body, op=secrets.token_hex(16)), status=409)
        return summary(result["queue"])
    if op == "view":
        data = await call("/api/v1/overview")
        return [
            dict(
                id=d["id"],
                online=d["online"],
                node=d.get("nodeId"),
                physical=d.get("studioPhysical"),
                alternate=d.get("alternateOf"),
                updated=d.get("updated"),
                nozzle=((d.get("temperatures") or {}).get("nozzle") or [None])[0],
                count=len(d.get("printQueue", {}).get("items", [])),
            )
            for d in data["devices"]
            if not d.get("alternateOf")
        ]
    if op == "mark":
        for _ in range(100):
            sample()
            if len(api.sample["devices"]) == 3 and all(
                r["temperatures"]["nozzle"][0] == job["number"] for r in api.sample["devices"]
            ):
                return True
            await asyncio.sleep(0.1)
        raise AssertionError("No new observation")
    if op == "download":
        return await call("/manage/studio/tasks/" + job["uid"] + "/download", binary=True)
    if op == "get":
        return await call(job["path"], status=job.get("status", 200))
    if op == "labels":
        return dict(node=hereKey, fingerprint=room.workspace.status()["local"]["fingerprint"])
    if op == "post":
        return await call(job["path"], job["body"], job.get("status", 200))
    if op == "files":
        return dict(
            count=len(list((home / "studio").rglob("*.sqlite3"))),
            ready=c.ready(),
            paths=len(c.devices.dynamic),
            authorized=bool(c.me),
            leak=leaks(),
        )
    raise AssertionError(op)


async def run(request):
    n = request["request"]
    try:
        data = await incoming(request) if request.get("inbound") else await handle(request)
        reply(id=n, data=data)
    except BaseException as exc:
        traceback.print_exc(file=sys.stderr)
        reply(id=n, error=type(exc).__name__ + ":" + str(exc)[:220])


async def pulse():
    while True:
        net(peers)
        await asyncio.sleep(4)
        if room.links and peers:
            await asyncio.gather(
                *(room.pull(pk) for pk in list(room.links) if pk in peers), return_exceptions=True
            )


async def main():
    enable_lan()
    net(me)
    if not room.key:
        room.change(dict(action="enable"))
    if source:
        for p in api.printers:
            start(p)
        import types

        c.catalog.inventory = types.SimpleNamespace(response=goods)
    await room.views.start()
    asyncio.create_task(pulse())
    reply(
        boot=me,
        pid=os.getpid(),
        node=hereKey,
        version=api.app.version,
        local=len(api.config["devices"]),
        keysInFixture=sum("code" in v for v in serials.values()),
    )
    while raw := await asyncio.to_thread(sys.stdin.buffer.readline):
        job = json.loads(raw)
        if "reply" in job:
            f = pending.get(job["reply"])
            if f and not f.done():
                f.set_result(job["data"])
        else:
            asyncio.create_task(run(job))
    if "runner" in globals():
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
    else:
        c.disconnect()
    for p in api.printers:
        await asyncio.to_thread(p.stop)

    await room.views.close()
    await room.files.close()


asyncio.run(main())
