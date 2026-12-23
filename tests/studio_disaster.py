"""Fault injection across real, isolated Labtender workers. No real user files or credentials."""

import sys, io, asyncio, time, base64, json, hashlib, tempfile, zipfile, secrets, argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if Path.cwd() != ROOT or not __debug__ or __name__ != "__main__":
    raise RuntimeError("Run as a script from the project root with assertions enabled")
sys.path[0:0] = [str(ROOT), str(ROOT / "tests")]
from studio_broker import Broker, fixtures
from test_new_jobs import sliced
from deploy.package import MODULES, TEMPLATES, MCP

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--auto", action="store_true", help="automatically replace correlated voters and lose a site")
parser.add_argument("--full", action="store_true", help="lose a separate founding member along with the source")
parser.add_argument("--pending", action="store_true", help="withhold the only simulated print acknowledgement")
parser.add_argument(
    "--view", action="store_true", help="watch the actual dashboard using headless Chromium, requires a built UI"
)
options = parser.parse_args()
full = options.full
pending = options.pending
if options.auto and (full or pending):
    parser.error("--auto is a separate no-physical-commands drill")
q = ROOT / "artifacts/local-qa"
q.mkdir(exist_ok=True, parents=True)
q = Path(tempfile.mkdtemp(prefix="loss-", dir=q))
tag = "proof"
rig = {}
fixture = fixtures()
from PIL import Image

thumbnail = io.BytesIO()
Image.new("RGB", (140, 140), "#6278b3").save(thumbnail, "PNG")
fixture3mf = sliced(extra={"Metadata/plate_2.png": thumbnail.getvalue()})
actors = {}
boot = (ROOT / "tests/studio_disaster_boot.py").read_text()
ticks = time.monotonic()
events = []
metrics = dict(status={}, packets=0, sent=0, received=0, failures=0, blocked=0)
links = []


def log(event, **data):
    elapsed = round(time.monotonic() - ticks, 2)
    print(elapsed, event, json.dumps(data, ensure_ascii=False, separators=(",", ":"))[:340], flush=True)
    events.append(dict(t=elapsed, event=event, **data))
    (q / (tag + ".json")).write_text(
        json.dumps(dict(events=events, metrics=metrics), indent=2, ensure_ascii=False)
    )


def bundle(who):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in [
            *(n + ".py" for n in MODULES),
            *("agent_mcp/" + n + ".py" for n in MCP),
            *("templates/" + n + ".json" for n in TEMPLATES),
            "templates/registry/current.json",
        ]:
            assert Path(p).is_file() and not Path(p).is_symlink()
            z.write(p, p)
        z.write(ROOT / "tests/studio_disaster_worker.py", "drill_worker.py")
        if who == "a":
            z.writestr("slice.3mf", fixture3mf)
        devices = {}
        if who in "ab":
            for serial, b in rig.items():
                v = b.identity
                devices[serial] = dict(ip=v["ip"], port=b.port)
                if who == "a":
                    devices[serial]["code"] = v["code"]
        z.writestr("fixture.json", json.dumps(dict(ca=fixture["ca"], serials=devices)))
    return buf.getvalue()


class Actor:
    def __init__(self, k):
        self.k = k
        self.live = False
        self.boot = asyncio.Queue()
        self.done = asyncio.Queue()
        self.inflight = {}
        self.n = 0
        self.location = "local"

    async def start(self):
        blob = bundle(self.k)
        self.blob = hashlib.sha256(blob).hexdigest()
        cmd = [sys.executable, "-I", "-u", "-B", "-c", boot, self.k]
        data = base64.b64encode(blob) + b"\n"
        self.p = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=open(q / (tag + "-" + self.k + ".err"), "wb"),
            limit=12 * 1024**2,
        )
        self.reader = asyncio.create_task(self.loop())
        self.write(data)
        await self.p.stdin.drain()
        await self.up()

    async def up(self):
        obj = await asyncio.wait_for(self.boot.get(), 75)
        assert obj, (self.k, "worker exited")
        if hasattr(self, "node"):
            assert obj["node"] == self.node and obj["pid"] != self.pid
        if self.k != "a":
            assert obj["keysInFixture"] == obj["local"] == 0
        self.live = True
        self.pid = obj["pid"]
        self.node = obj["node"]
        log(
            "boot",
            actor=self.k,
            host=self.location,
            process=self.pid,
            identity=self.node,
            sha256=self.blob,
            unsealedFixtureCodes=obj["keysInFixture"],
            configured=obj["local"],
        )

    async def loop(self):
        try:
            while line := await self.p.stdout.readline():
                if not line.startswith(b"{"):
                    continue
                obj = json.loads(line)
                if "bundle" in obj:
                    assert obj["bundle"] == self.blob

                elif "boot" in obj:
                    self.boot.put_nowait(obj)
                elif "killed" in obj:
                    self.done.put_nowait(obj)
                elif "out" in obj:
                    asyncio.create_task(self.forward(obj, self.pid))
                elif "id" in obj:
                    f = self.inflight.get(obj["id"])
                    if f and not f.done():
                        f.set_result(obj)
                elif obj.get("cleaned"):
                    self.cleaned = True
        finally:
            for f in self.inflight.values():
                if not f.done():
                    f.set_exception(RuntimeError(self.k + " exited"))
            self.boot.put_nowait(None)

    def write(self, msg):
        self.p.stdin.write(
            msg if isinstance(msg, bytes) else json.dumps(msg, separators=(",", ":")).encode() + b"\n"
        )

    async def forward(self, body, pid):
        dest = actors.get(body.pop("dest"))
        n = body.pop("out")
        metrics["packets"] += 1
        metrics["sent"] += len(body["data"]) * 3 // 4
        try:
            if not dest or not dest.live or not self.live:
                raise ConnectionError
            if (self.k, dest.k) in links:
                metrics["blocked"] += 1
                raise ConnectionError
            answer = await dest.request(inbound=True, src=self.k, **body)
            status = str(answer.get("status", 0))
            metrics["status"][status] = metrics["status"].get(status, 0) + 1
            metrics["received"] += len(answer.get("data", "")) * 3 // 4
        except Exception as exc:
            metrics["failures"] += 1
            if not isinstance(exc, ConnectionError):
                print("forward", self.k, dest.k, str(exc)[:130], file=sys.stderr)
            answer = {"network": True}
        if self.live and self.pid == pid and not self.p.stdin.is_closing():
            self.write(dict(reply=n, data=answer))

    async def request(self, **params):
        self.n += 1
        nonce = self.n
        f = self.inflight[nonce] = asyncio.get_running_loop().create_future()
        try:
            assert self.live
            self.write(dict(request=nonce, **params))
            await self.p.stdin.drain()
            obj = await asyncio.wait_for(f, 120)
            if obj.get("error"):
                raise RuntimeError((self.k, params.get("action"), obj["error"]))
            return obj["data"]
        finally:
            self.inflight.pop(nonce, None)

    async def crash(self, offline=True):
        self.live = False
        self.write(b"CRASH\n" if offline else b"RESTART\n")
        result = await asyncio.wait_for(self.done.get(), 18)
        assert result["killed"] == self.pid and result["offline"] == offline
        log("source-removed" if offline else "cold-restart", actor=self.k, **result)
        if not offline:
            await self.up()

    async def rejoin(self):
        self.write(b"REJOIN\n")
        await self.up()

    async def close(self):
        self.live = False
        if not hasattr(self, "p"):
            return
        if self.p.returncode is None and not self.p.stdin.is_closing():
            self.write(b"STOP\n")
            self.p.stdin.close()
        await asyncio.wait_for(self.reader, 30)
        await self.p.wait()
        return self.p.returncode == 0 and getattr(self, "cleaned", False)


async def do(k, cmd, **kwargs):
    return await actors[k].request(action=cmd, **kwargs)


async def on(keys, cmd, **kwargs):
    return await asyncio.gather(*(do(k, cmd, **kwargs) for k in keys))


async def start(keys):
    for k in keys:
        actors[k] = Actor(k)
    results = await asyncio.gather(*(actors[k].start() for k in keys), return_exceptions=True)
    for value in results:
        if isinstance(value, BaseException):
            raise value


async def wire(keys, cycles=2):
    await on(keys, "net", visible=keys)
    for _ in range(cycles):
        await on(keys, "pull")


async def sync(keys, n=3):
    for i in range(n):
        for k in keys:
            await do(k, "sync")


async def group(keys, n=3):
    await wire(keys)
    await sync(keys, n)
    states = await on(keys, "state")
    # These independent reads can straddle a new background decision.
    # Observe delivery without driving a sync or reissuing any operation.
    # Equal positions must also have the exact same signed history.
    until = time.monotonic() + 15
    while len({row["slot"] for row in states}) != 1 and time.monotonic() < until:
        log("converging", keys=keys, slots=[row["slot"] for row in states])
        await asyncio.sleep(0.5)
        states = await on(keys, "state")
    log(
        "members",
        keys=keys,
        live=[d["connected"] for d in states],
        utc=[d["utc"] for d in states],
        mode=[(x["links"], x["peers"], x["members"], x["slot"], x["clean"]) for x in states],
    )
    assert all(o["ready"] and o["clean"] and o["members"] >= len(keys) for o in states)
    assert len(set(o["slot"] for o in states)) == 1
    assert len({o["head"] for o in states}) == 1


async def admit(sponsor, guest, agree=True):
    ticket = await do(sponsor, "invite", code=(await do(guest, "status"))["code"])
    await do(guest, "join", ticket=ticket, agree=agree)


async def check(k, key):
    info = await do(k, "info", key=key)
    log("audit", actor=k, detail=info)
    assert info["paths"] == 3 if k == "b" else info["paths"] == 0
    assert info["count"] == info["unique"] == 3 and info["covered"] and not info["incomplete"], info
    card = await do(k, "get", path="/manage/studio/resolve?node=" + actors["a"].node + "&device=test&record=1")
    assert card["physical"] == key and card["id"] in info["historyIDs"]
    assert info["loaded"] == 3 and not info["missing"] and not info["leak"]
    assert info["history"] == [20, 5] and len(set(info["historyIDs"])) == 25
    assert info["trash"] == 1 and info["report"] == 25 and len(set(info["rolls"])) == 2
    assert info["hashes"] == hashes and info["order"] == order and command_count() <= int(pending)
    assert info["card"]["node"] == actors["a"].node and info["photo"] in hashes
    log("business-archive", actor=k, card=info["card"]["key"], picture=info["photo"], files=len(hashes))
    assert info["locked"] == info["pending"]
    assert info["local"] == (3 if k == "a" else 0)
    assert await do(k, "download", uid=order[0]) == hashlib.sha256(fixture3mf).hexdigest()
    return info


async def verify_cold(k):
    res = await do(k, "cold-audit")
    log("independent-open", actor=k, proof=res)
    assert res["listed"] == res["recovered"] and not res["missing"], res


async def survey(keys):
    for i in range(4):
        res = await do("c", "survey")
        log("distinct-stores", actor="c", members=keys, proof=res)
        if res["listed"] == res["checked"] == res["protected"] == len(hashes) + 4 and not res["missing"]:
            return
        await sync(keys, 1)
        await on(keys, "check")
    raise AssertionError(res)


view_proc = None


async def inspect_browser(stage, live, jobs=3, open=False, shot=True):
    if not options.view:
        return
    global view_proc
    url = await do("c", "web") if open else None
    if not view_proc:
        view_proc = await asyncio.create_subprocess_exec(
            "node",
            str(ROOT / "tests/studio_watch.mjs"),
            str(q / (tag + "-view")),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=(q / (tag + "-view.err")).open("wb"),
        )
    obj = dict(stage=stage, jobs=jobs, live=live, shot=shot, url=url,
               locked=pending and stage in ("takeover", "offline"))
    view_proc.stdin.write(json.dumps(obj).encode() + b"\n")
    await view_proc.stdin.drain()
    line = await asyncio.wait_for(view_proc.stdout.readline(), 55)
    assert line, "viewer failed"
    result = json.loads(line)
    log("browser", **result)
    assert "error" not in result, result


async def editable(key):
    # A fresh observation may precede the next quorum round. Leave the
    # application worker to refresh the hint without calling sync ourselves.
    start = time.monotonic()
    while time.monotonic() - start < 25:
        status = await do("c", "editable", key=key)
        if status["editable"]:
            log("editing-restored", wait=round(time.monotonic() - start, 2), **status)
            return
        await asyncio.sleep(0.4)
    raise AssertionError(("edit unavailable after reconnect", status))


async def edit_and_restore(key):
    """Change only the synthetic plan. Inspect the receipt on a different machine."""
    original = await do("b", "plan", key=key)
    assert original["order"] == order and len(order) >= 2
    for sequence in [order[::-1], order]:
        op = secrets.token_hex(16)
        result = await do("c", "reorder", key=key, op=op, order=sequence)
        assert result["order"] == sequence and result["revision"] == original["revision"] + 1
        receipt = await do("b", "readback", key=key, op=op)
        assert receipt == result == await do("b", "plan", key=key)
        log("edit-on-mac", confirmedBy="b", duplicate="idempotent", stale=409, **receipt)
        original = result


async def failure_series(keys, key, baseline):
    for i, kind in enumerate(["timeout", "timeout", "502", "502", "late", "", "late", "", "502", ""]):
        await do("c", "glitch", kind=kind)
        await do("c", "net", visible=keys)
        await do("c", "pull")
        if kind == "late":
            await do("c", "net", visible="c")
        if not kind:
            await wire(keys, 2)
            await editable(key)
        info = await check("c", key)
        log(
            "interruption",
            kind=kind or "reconnected",
            visible=info["count"],
            live=info["live"],
            armed=info["armed"],
            at=info["updated"],
            faults=info["failures"],
            hist=info["history"],
            report=info["report"],
            files=len(info["hashes"]),
            tags=len(info["rolls"]),
        )
        assert info["historyIDs"] == baseline["historyIDs"] and info["updated"]
        if info["live"] == 0:
            assert info["armed"] == 0
        if kind in ("timeout", "502", "late"):
            assert info["live"] == info["armed"] == 0, (kind, info["clues"])
        if not kind:
            assert info["live"] == info["armed"] == 3 and not info["readOnly"]
        await inspect_browser("fault-" + str(i), info["live"], shot=i in (0, 5))
    assert all(info["failures"].get(k, 0) >= 2 for k in ("timeout", "502", "late"))


async def automatic_failover(keys, key, before):
    """A and B share a location. Only the signed policy may replace a voter."""
    ids = {v.node: k for k, v in actors.items()}
    until = time.monotonic() + 225
    while time.monotonic() < until:
        await wire(keys, 1)
        await sync(keys, 1)
        states = await on(keys, "state")
        roster = {ids[k] for k in states[0]["voters"]}
        assert all(s["placement"]["automatic"] and s["majority"] == 2 and s["streams"] for s in states)
        if {"c", "d"} <= roster and all(s["voters"] == states[0]["voters"] for s in states):
            assert len(roster) == 3 and states[0]["placement"]["distinct"] == 3
            break
        await asyncio.sleep(4)
    else:
        raise AssertionError("No independent electorate")
    log("placement", voters=sorted(roster))
    await inspect_browser("before", 3, open=True)
    await actors["a"].crash()
    await actors["b"].crash(False)
    await on("bcd", "net", visible="bcd")
    await on("bcd", "startup")
    until = time.monotonic() + 85
    while time.monotonic() < until:
        await on("bcd", "pull")
        if (await do("b", "startup-state"))["paths"] == 3:
            break
        await asyncio.sleep(1)
    else:
        raise AssertionError("No automatic paths")
    for device in rig.values():
        device.marker = 61
        device.push()
    await wire("bcd")
    await editable(key)
    await on("bcd", "check")
    after = await check("c", key)
    assert after["source"] == actors["b"].node and after["temps"]["nozzle"][0] == 61
    assert after["historyIDs"] == before["historyIDs"] and after["plans"] == before["plans"]
    await verify_cold("b")
    await inspect_browser("takeover", 3)
    await edit_and_restore(key)
    await actors["b"].crash()
    await wire("cd")
    await editable(key)
    await on("cd", "check")
    for sequence in (order[::-1], order):
        op = secrets.token_hex(16)
        result = await do("c", "reorder", key=key, op=op, order=sequence)
        receipt = await do("d", "readback", key=key, op=op)
        assert receipt == result and result["order"] == sequence
    log("shared-domain-down", voters=sorted(roster), count=len(order), prints=command_count())
    await inspect_browser("office-down", 0)
    await actors["c"].crash(False)
    await wire("c", 0)
    await do("c", "check")
    offline = await check("c", key)
    assert offline["readOnly"] and offline["live"] == 0
    draft = await do("c", "local-write")
    await actors["c"].crash(False)
    await wire("c", 0)
    restored = await do("c", "get-draft", uid=draft["id"])
    assert restored["phase"] == "saved" and restored["sha"] == draft["sha"]
    await wire("cd")
    await do("c", "startup")
    until = time.monotonic() + 90
    while time.monotonic() < until:
        await wire("cd", 1)
        if (await do("d", "state"))["index"] == (await do("c", "state"))["index"]:
            await do("d", "check")
            if reply := await do("d", "get-draft", uid=draft["id"]):
                break
        await asyncio.sleep(1)
    else:
        raise AssertionError("Draft not repaired")
    assert restored == reply and command_count() == 0
    log("draft-repaired", match=True, votes=0, prints=command_count())
    await verify_cold("d")


async def scenario():
    global hashes, order
    keys = "dabc" if full else "abc"
    await start(keys)
    await wire(keys, 0)
    first = await do("a", "add", count=2)
    log("existing", count=len(first), beforeEnrollment=True)
    key = first[0]
    sponsor = keys[0]
    await do(sponsor, "create")
    for k in keys[1:]:
        await admit(sponsor, k)
    await group(keys, 4)
    if full:
        await do("d", "council", nodes=[actors[k].node for k in "abc"])
        await group(keys, 2)
    assert set((await do("b", "state"))["voters"]) == {actors[k].node for k in "abc"}
    if options.auto:
        await start("d")
        keys = "abcd"
        await wire(keys, 0)
        await admit("a", "d")
        await group(keys, 4)
        assert actors["d"].node not in (await do("a", "state"))["voters"]
    assignment = {actors[k].node: ("pi-shelf" if k in "ab" else "mac" if k == "c" else "ubuntu") for k in keys}
    await do("b", "domains", assignment=assignment)
    await group(keys, 1)
    await do("a", "devices")
    await wire(keys)
    cold = await do("c", "view")
    assert len(cold) == 2 and all(v["node"] == actors["a"].node and v["online"] for v in cold), cold
    await sync(keys, 1)
    await on(keys.replace("a", ""), "devices")
    states = await on(keys, "state")
    log("two", paths=[(d["profiles"], d["paths"], d["local"]) for d in states])
    assert all(d["profiles"] == 2 for d in states) and states[keys.index("b")]["paths"] == 2
    devices = await do("a", "add", count=3)
    await do("a", "devices")
    await sync(keys, 1)
    await on(keys.replace("a", ""), "devices")
    assert (await do("b", "state"))["paths"] == 3
    hashes = await do("a", "seed")
    log("seed", sha=hashes)
    await do("a", "save")
    await sync(keys, 1)
    coverage = await on(keys, "check")
    log(
        "before-legacy-pulls",
        reachable=[(m["me"], m["connected"], m["ready"], m["clean"]) for m in await on(keys, "state")],
        gaps=[len(m["replicas"]["missing"]) for m in coverage],
    )
    # This driver normally advances the application discovery loop one tick at
    # a time. Pull again after the initial content pass and before the one-time
    # cutover, which legitimately requires all source inventories to be live.
    await wire(keys, 2)
    log("verified-legacy-links", reachable=[(m["me"], m["connected"]) for m in await on(keys, "state")])
    if options.auto:
        order = await do("c", "bulk", key=key)
    else:
        order = await do("c", "migrate", key=key, expected=3)
        for other in devices[1:]:
            await wire(keys, 1)
            assert await do("c", "migrate", key=other, expected=0) == []
    log("migrate", order=order, plans=len(devices))
    await group(keys, 1)
    await on(keys, "check")
    a = await check("a", key)
    b = await check("b", key)
    before = await check("c", key)
    log("before", rows=await do("c", "view"))
    assert a["historyIDs"] == b["historyIDs"] == before["historyIDs"]
    await survey(keys)
    if options.auto:
        await automatic_failover(keys, key, before)
        return
    await do("c", "startup")
    await inspect_browser("before", 3, open=True)
    await failure_series(keys, key, before)
    # Voters receive and persist the proposal but the entire final
    # broadcast vanishes. Only c has its coordinator timer running.
    # Do not issue a pull or drive any peer coordinator in this interval.
    started = time.monotonic()
    missing = await do("c", "drop-final", assignment={k: "copy-" + v for k, v in assignment.items()})
    while time.monotonic() - started < 36:
        positions = {o["me"]: o["slot"] for o in await on(keys, "state")}
        if min(positions.values()) >= missing:
            log("decision-restored", slot=missing, positions=positions,
                elapsed=round(time.monotonic() - started, 2))
            break
        await asyncio.sleep(0.35)
    else:
        raise AssertionError(("decision missing after reconnect", missing, positions))
    await editable(key)
    victim = await do("a", "labels")
    if pending:
        # Let the other voters durably update metadata while the sender
        # misses a broadcast. Reconnect transport, but do not sync the
        # sender. Its first vote must recover the certified prefix before
        # considering a claim. Never repeat the user's start request.
        previous = await do("a", "hold-inbound")
        await do("a", "net", visible="a")
        await wire("bc", 2)
        await do("c", "domains", assignment={k: "qa-" + v for k, v in assignment.items()})
        await wire(keys, 2)
        # Prove that the fault actually blocks a signed inbound RPC. A fast
        # repair must not silently turn this into an up-to-date sender test.
        assert await do("b", "check-partition", node=actors["a"].node)
        voters = await on("abc", "state")
        assert voters[0]["held"] > 0 and voters[0]["slot"] == previous < min(m["slot"] for m in voters[1:]), voters
        first_device().ack = None
        log("before-claim", held=voters[0]["held"], voters=[(m["me"], m["slot"], m["connected"]) for m in voters])
        result = await do("a", "uncertain")
        assert command_count() == 1 and first_device().commands[0][0] == "project_file"
        caught = (await do("a", "state"))["slot"]
        assert caught >= max(m["slot"] for m in voters) + 2
        log("unanswered", count=command_count(), command="project_file", slot=caught, **result)
        await sync(keys, 1)
        assert (await do("b", "info", key=key))["pending"] == "uncertain"
    await asyncio.gather(*(actors[k].crash() for k in keys if k not in "bc"))
    await actors["b"].crash(False)
    await on("bc", "net", visible="bc")
    await do("b", "startup")
    for i in range(200):
        if (await do("b", "startup-state"))["paths"] == 3:
            break
        await asyncio.sleep(0.35)
    else:
        raise AssertionError("no automatic takeover")
    log("paths-restored", actor="b", paths=3, process=actors["b"].pid)
    for device in rig.values():
        device.marker = 61
        device.push()
    await do("b", "mark", number=61)
    # No controller pull or sync between losing the source and seeing the
    # fresh readings. Only the running members and their normal polls may
    # make progress. Reading c's local dashboard is the user's observation.
    until = time.monotonic() + 40
    while time.monotonic() < until:
        observed = await do("c", "view")
        assert len(observed) == 3 and {r["physical"] for r in observed} == set(devices)
        if all(r["online"] and r["node"] == actors["b"].node and r["nozzle"] == 61
               and r["updated"] > before["updated"] for r in observed):
            log("auto-observation", rows=observed)
            break
        await asyncio.sleep(0.25)
    else:
        raise AssertionError(("no automatic remote observation", observed))
    await editable(key)
    await on("bc", "check")
    await check("b", key)
    after = await check("c", key)
    await verify_cold("b")
    await survey("bc")
    assert after["historyIDs"] == before["historyIDs"]
    view = await do("c", "view")
    log("takeover", rows=view)
    assert len(view) == 3 and all(row["online"] and row["node"] == actors["b"].node for row in view)
    assert before["source"] == actors["a"].node and after["source"] == actors["b"].node
    assert after["updated"] > before["updated"] and after["temps"]["nozzle"][0] == 61
    assert after["armed"] == (2 if pending else 3) and not after["readOnly"]
    assert after["plans"] == before["plans"] == a["plans"] == b["plans"]
    await inspect_browser("takeover", 3)
    await actors["c"].crash(False)
    await wire("c", 0)
    await do("c", "check")
    offline = await check("c", key)
    await verify_cold("c")
    assert (await do("c", "survey"))["protected"] == 0
    await inspect_browser("offline", 0, open=True)
    assert offline["readOnly"]
    assert offline["plans"] == before["plans"]
    assert offline["live"] == 0 and offline["historyIDs"] == after["historyIDs"]
    assert offline["pending"] == ("uncertain" if pending else None)
    await group("bc", 2)
    await do("c", "startup")
    if pending:

        async def outcome(name):
            first_device().data.update(gcode_state="RUNNING", subtask_name=name)
            first_device().push()
            reply = await do("b", "confirm", key=key, name=name)
            return dict(reply, count=command_count())

        name = await do("b", "active_name", key=key)
        mismatch = await outcome("NOT-THE-REQUEST")
        assert mismatch == dict(count=1, pending=True, waiting=3), mismatch
        matched = await outcome(name)
        log("receipt-match", mismatch=mismatch, matched=matched)
        assert matched == dict(count=1, pending=False, waiting=2), matched
        order = order[1:]
        await sync("bc", 2)
        await check("c", key)
    await wire("bc", 2)
    await editable(key)
    await edit_and_restore(key)
    await check("c", key)
    await inspect_browser("updated", 3, len(order))
    await start("e")
    await wire("bce", 0)
    await admit("b", "e")
    await group("bce", 4)
    # A successful read can fetch a missing object. Require all background
    # repairs before the first API read, then verify them in a cold process.
    await do("e", "startup")
    until = time.monotonic()+120
    gaps = []
    while time.monotonic() < until:
        progress = await do("e", "recovery")
        if not gaps or gaps[-1] != len(progress["missing"]):
            gaps.append(len(progress["missing"]))
            log("background-repair",checked=progress["checked"],missing=gaps[-1])
        if progress["checked"] == progress["listed"] == len(hashes) + 4:
            break
        await asyncio.sleep(1)
    else:
        raise AssertionError(("missing after automatic repair", gaps))
    assert (await check("e", key))["plans"] == before["plans"]
    await actors["e"].crash(False)
    await wire("e", 0)
    await do("e", "check")
    assert (await check("e", key))["plans"] == before["plans"]
    await verify_cold("e")
    await group("bce", 2)
    await do("c", "remove", **victim)
    await group("bce", 3)
    assert (await do("b", "state"))["paths"] == 0
    assert (await do("c", "probe"))["rotation"] == 3
    log("rotation-required", paths=0)
    codes = {}
    for serial, device in rig.items():
        codes[serial] = device.identity["code"] = secrets.token_hex(4)
        for writer in list(device.writers):
            writer.close()
    assert await do("b", "rotate", codes=codes) == 3
    await sync("bce", 2)
    await on("bce", "devices")
    await on("bce", "check")
    await check("c", key)
    await actors["a"].rejoin()
    await wire("abce", 5)
    for _ in range(2):
        await on("abce", "pull")
    victimState = await do("a", "files")
    log("revoked-return", **victimState)
    assert not victimState["ready"] and not victimState["authorized"] and not victimState["paths"]
    await check("c", key)
    assert command_count() == int(pending)
    log(
        "survived",
        splitFounder=full,
        totalPrints=command_count(),
        credentialGrants=sum(b.accepted for b in rig.values()),
    )


def first_device():
    return next(iter(rig.values()))


def command_count():
    return sum(len(device.commands) for device in rig.values())


async def telemetry():
    while True:
        for device in rig.values():
            device.push()
        await asyncio.sleep(3)


async def main():
    print("Evidence:", q)
    with tempfile.TemporaryDirectory(prefix="test-printers-") as folder:
        try:
            for serial, values in fixture["serials"].items():
                device = Broker(serial, values)
                await device.start(Path(folder))
                rig[serial] = device
            push = asyncio.create_task(telemetry())
            try:
                await run()
            finally:
                push.cancel()
                await asyncio.gather(push, return_exceptions=True)
        finally:
            await asyncio.gather(*(b.stop() for b in rig.values()))


async def run():
    try:
        await scenario()
        log("PASSED", metrics=metrics)
    finally:
        if view_proc and view_proc.returncode is None:
            view_proc.stdin.close()
            try:
                await asyncio.wait_for(view_proc.wait(), 8)
            except TimeoutError:
                view_proc.terminate()
                await view_proc.wait()
        result = await asyncio.gather(*(a.close() for a in actors.values()), return_exceptions=True)
        log("cleanup", verified=[str(x)[:50] for x in result])
        assert all(r is True for r in result)


asyncio.run(main())
