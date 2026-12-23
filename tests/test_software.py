"""Use synthetic releases, both platform service adapters and no physical devices."""
import asyncio
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace as Object
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException
import httpx

from admin import persist
import mesh
import release_update as client
import software_update as sw
from deploy import host, package
from deploy.windows import updater


CURRENT = "0.21.1"
TARGET = "0.22.0"
DATA = b"verified update"
DIGEST = hashlib.sha256(DATA).hexdigest()
RELEASE = dict(version=TARGET, digest=DIGEST, size=len(DATA), notes="更新说明")
INSTALL = dict(action="install", version=TARGET)
AUTO = dict(action="configure", auto=True)


def reply(data):
    value = io.BytesIO(data)
    value.status = 200
    return value


def github(platform, **changes):
    asset = dict(name=client.asset_name(TARGET, platform), state="uploaded",
                 browser_download_url=client.asset_url(TARGET, platform),
                 size=len(DATA), digest="sha256:" + DIGEST)
    doc = dict(tag_name="v" + TARGET, draft=False, prerelease=False, body=RELEASE["notes"], assets=[asset])
    doc.update(changes)
    return reply(json.dumps(doc).encode())


class Releases(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_each_platform_rechecks_exact_asset_and_hash_before_install(self):
        claim = dict(lease="a" * 64, target=TARGET, digest=DIGEST)
        for platform in ("windows", "linux", "macos-arm64", "macos-x86_64"):
            def install(path, target, lease):
                self.assertEqual(path.read_bytes(), DATA)
                self.assertEqual((target, lease), (TARGET, claim["lease"]))
            with patch.object(client, "exchange", return_value=claim), patch.object(
                client, "fetch", side_effect=[github(platform), reply(DATA)]
            ) as fetch:
                client.perform(platform, CURRENT, self.root, install)
                self.assertEqual(fetch.call_args_list[-1].args[0], client.asset_url(TARGET, platform))
            for artifact in [DATA + b"x", DATA[:-1], DATA[::-1]]:
                with patch.object(client, "exchange", return_value=claim) as exchange, patch.object(
                    client, "fetch", side_effect=[github(platform), reply(artifact)]
                ), self.assertRaises(ValueError):
                    client.perform(platform, CURRENT, self.root, lambda *_: self.fail())
                exchange.assert_called_with("failed", lease=claim["lease"])
            self.assertEqual(list(self.root.iterdir()), [])

    def test_opt_in_mirrors_only_fetch_verified_public_packages(self):
        for platform in ("windows", "linux", "macos-arm64", "macos-x86_64"):
            url = client.asset_url(TARGET, platform)
            for source, prefix in (("ghfast", "https://ghfast.top/"),
                                   ("ghproxy", "https://gh-proxy.com/")):
                claim = dict(lease="b"*64, digest=DIGEST, target=TARGET, source=source)
                for failure in (None, OSError(), reply(DATA[::-1]), reply(DATA[:-1]), reply(DATA+b"!")):
                    responses = [github(platform)]
                    expected = [client.LATEST, prefix+url]
                    if failure is not None:
                        responses.append(failure)
                        expected.append(url)
                    responses.append(reply(DATA))
                    install = Mock(side_effect=lambda path, *_: self.assertEqual(path.read_bytes(), DATA))
                    with patch.object(client, "exchange", return_value=claim), patch.object(
                        client, "fetch", side_effect=responses
                    ) as fetch:
                        client.perform(platform, CURRENT, self.root, install)
                        install.assert_called_once()
                        self.assertEqual([call.args[0] for call in fetch.call_args_list], expected)
                        self.assertEqual(list(self.root.iterdir()), [])
                # No official metadata => no mirror call at all. Neither transport
                # is ever allowed to supply a replacement checksum.
                for responses in ([OSError()], [github(platform), reply(DATA[::-1]), reply(DATA[::-1])]):
                    with patch.object(client, "exchange", return_value=claim), patch.object(
                        client, "fetch", side_effect=responses
                    ) as fetch, self.assertRaises((OSError, ValueError)):
                        client.perform(platform, CURRENT, self.root, lambda *_: self.fail())
                    self.assertEqual(fetch.call_count, len(responses))
                with patch.object(client, "fetch", side_effect=OSError) as fetch, self.assertRaises(InterruptedError):
                    client.download(RELEASE, platform, self.root / "no-file", Mock(side_effect=[False, True]),
                                    source=source)
                self.assertEqual(fetch.call_count, 1)
        with patch.object(client, "fetch") as fetch, self.assertRaises(ValueError):
            client.download(RELEASE, "linux", self.root / "no-file", source="https://unknown.example/")
        fetch.assert_not_called()

    def test_mirror_request_does_not_receive_credentials_or_follow_foreign_redirects(self):
        public = client.DOWNLOAD_SOURCES["ghfast"] + client.asset_url(TARGET, "linux")
        with patch.object(client, "build_opener") as opener:
            client.fetch(public)
            proxy, redirect = opener.call_args.args
            self.assertEqual(proxy.proxies, {})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, public)
            self.assertEqual(request.header_items(), [("User-agent", "Labtender-Updater")])
            for url in ("http://ghfast.top/test", "https://other.example/", "https://github.com@127.0.0.1/"):
                with self.assertRaises(ValueError):
                    redirect.redirect_request(request, None, 302, "", {}, url)

    def test_no_downgrade_no_untrusted_artifacts_or_redirects(self):
        with patch.object(client, "fetch", return_value=github("linux")):
            self.assertIsNone(client.latest("1.2.0", "linux"))
        for invalid in (dict(prerelease=True), dict(draft=True), dict(tag_name="v1.2.3-beta"),
                        dict(tag_name="v0.22.0/next"), dict(assets=[])):
            with patch.object(client, "fetch", return_value=github("linux", **invalid)), self.assertRaises(ValueError):
                client.latest(CURRENT, "linux")
        doc = json.loads(github("windows").read())
        for bad in [dict(browser_download_url="https://elsewhere.invalid/setup.exe"), dict(digest=None),
                    dict(name="installer.exe"), dict(state="pending"), dict(size=999999999)]:
            doc["assets"] = [json.loads(github("windows").read())["assets"][0] | bad]
            with patch.object(client, "fetch", return_value=reply(json.dumps(doc).encode())), self.assertRaises(ValueError):
                client.latest(CURRENT, "windows")
        for href in ("http://github.com/file", "https://github.com@bad.invalid/", "https://example.com"):
            with self.assertRaises(ValueError):
                client.GitHubRedirect().redirect_request(Object(full_url="https://github.com"), None, 302, "", {}, href)
        claim = dict(lease="a" * 64, target=TARGET, digest="b" * 64)
        with patch.object(client, "exchange", return_value=claim), patch.object(
            client, "fetch", side_effect=[github("linux")]
        ), self.assertRaises(ValueError):
            client.perform("linux", CURRENT, self.root, lambda *_: self.fail())

    def test_linux_release_parser_rejects_escape_links_duplicates_and_wrong_version(self):
        name = "labtender-" + TARGET
        for member in (name+"/../escape", name+"/link", "/etc/anything", name+"/duplicate", name+"/RELEASE.json"):
            path = self.root / "bundle.tar.gz"
            with tarfile.open(path, "w:gz") as f:
                i = tarfile.TarInfo(member)
                if member.endswith("link"):
                    i.type = tarfile.SYMTYPE
                    i.linkname = "outside"
                f.addfile(i)
                if member.endswith("duplicate"):
                    f.addfile(i)
            with self.assertRaises((ValueError, FileExistsError)):
                client.unpack(path, self.root, TARGET)
            self.assertFalse((self.root / "escape").exists())

    def test_verified_pi_bundle_and_immediate_pre_stop_guard(self):
        target = json.loads((package.ROOT / "package.json").read_bytes())["version"]
        if not (package.ROOT / "dist/index.html").exists():
            self.skipTest("requires built app")
        package.build(package.ROOT, self.root, "a" * 40)
        bundle = self.root / client.asset_name(target, "linux")
        root = client.unpack(bundle, self.root / "image", target)
        self.assertEqual(host.manifest(root)["version"], target)
        with patch.object(host, "BASE", self.root), patch.object(host, "DATA", self.root), patch.object(
                host, "ready"), patch.object(host, "allow_switch", side_effect=ValueError) as gate, patch.object(
                host, "system") as system, self.assertRaises(ValueError):
            host.switch(CURRENT, TARGET, scheduled="1" * 64)
        gate.assert_called_once_with(TARGET, "1" * 64)
        system.assert_not_called()


class Schedule(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.reason = ""
        self.latest = self.enterContext(patch.object(client, "latest", return_value=RELEASE))
        self.subject = self.start()

    def start(self, current=CURRENT):
        return sw.Updates(current, "linux", self.root, persist, lambda: self.reason)

    def claim(self):
        return self.subject.worker(dict(action="claim"))

    async def test_update_receipt_survives_restart_without_requeue(self):
        update = self.subject
        await update.change(dict(action="check"))
        install = INSTALL | {"operation": "f"*32}
        await update.change(install)
        await update.change(dict(action="cancel"))
        restored = self.start()
        await restored.change(install)
        self.assertIsNone(restored.data["scheduled"])
        self.assertEqual(restored.data["operations"], [{"id":"f"*32,"version":TARGET}])
        with self.assertRaises(HTTPException):
            await restored.change(install | {"version":CURRENT})
        self.assertEqual(self.start(TARGET).data["operations"], restored.data["operations"])

    async def test_mesh_send_only_and_no_settle_delay(self):
        s = self.subject
        await s.change(AUTO)
        await s.check()
        route = mesh.studio.Route(("a" * 32, "b" * 32, "c" * 32), "1" * 64)
        for operation in ("/manage/reprint/prepare", "/manage/reprint/start", "/manage/jobs/photo/start"):
            async def next_hop(*_):
                self.assertEqual(s.ready(), not operation.endswith("/start"))
            for path in (mesh.PREFIX + route.encode(operation), "/manage/mesh/peer/" + "c" * 32 + operation):
                await s.dispatch(dict(type="http", method="POST", path=path), None, None, next_hop)
                self.assertTrue(s.ready())

    async def test_manual_windows_switch_only_waits_for_send(self):
        s = self.subject
        s.platform = "windows"
        manual = dict(action="switch", lease="manual")
        self.reason = "正在发送打印任务"
        self.assertFalse(s.worker(manual)["ready"])
        self.reason = ""
        self.assertTrue(s.worker(manual)["ready"])

    async def test_installed_after_device_routes_like_serve(self):
        from admin import management
        admin = management({"lan": "192.0.2.0/24", "devices": []}, [], self.root, 8081)
        updates = self.subject
        updates.install(admin)

        async def dispatch(scope, receive, send):
            return await updates.dispatch(scope, receive, send, admin)

        base = "http://127.0.0.1:8081"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=dispatch),
                                     base_url=base, headers={"origin": base, "x-labtender": "manage"}) as api:
            source = dict(action="source", source="ghproxy")
            self.assertEqual((await api.get(sw.API)).json()["source"], "github")
            for headers in ({"origin": "http://other"}, {"x-labtender": "no"}):
                self.assertEqual((await api.post(sw.API, json=source, headers=headers)).status_code, 403)
            self.assertEqual((await api.post(sw.API, json=source)).status_code, 200)
            self.assertEqual((await api.get(sw.API)).json()["source"], "ghproxy")
            self.assertEqual(self.start().status()["source"], "ghproxy")
            self.assertTrue((await api.post(sw.API, json=AUTO)).json()["auto"])
            self.assertFalse((await api.post(sw.API, json=AUTO | {"auto": False})).json()["auto"])
            checked = await api.post(sw.API, json={"action": "check"})
            self.assertEqual(checked.json()["latest"]["version"], TARGET)
            self.latest.assert_called_once()
            self.assertEqual((await api.post(sw.API, json=INSTALL)).json()["phase"], "waiting")
            self.assertEqual((await api.post(sw.API, json=source)).status_code, 409)
            self.assertEqual((await api.post(sw.API, json={"action": "cancel"})).json()["phase"], "available")
            self.assertEqual((await api.post("/manage/bogus", json={})).status_code, 404)
            self.assertEqual((await api.post("/manage/confirm-address", json={})).status_code, 404)
            for action in ("save", "test", "enable", "disable", "remove"):
                result = await api.post("/manage/" + action, json={"id":"missing"})
                self.assertIn(result.status_code, (400, 409))
            self.assertFalse(mesh.permitted("POST", sw.API))

    async def test_download_source_persists_without_scheduling_or_trusting_urls(self):
        s = self.subject
        self.assertEqual(s.status()["source"], "github")
        for bad in ("https://any.example/", "other", [], None):
            with self.assertRaises(HTTPException):
                await s.change(dict(action="source", source=bad))
        await s.change(dict(action="source", source="ghproxy"))
        self.assertEqual(self.start().status()["source"], "ghproxy")
        self.assertFalse(s.status()["auto"])
        self.latest.assert_not_called()
        await s.check()
        await s.change(INSTALL)
        with self.assertRaises(HTTPException):
            await s.change(dict(action="source", source="ghfast"))
        self.assertEqual(self.claim()["source"], "ghproxy")
        await s.change(dict(action="cancel"))
        await s.change(dict(action="source", source="github"))
        data = json.loads(s.path.read_bytes())
        data.pop("source")
        persist(s.path, data)
        self.assertEqual(self.start().status()["source"], "github")

    async def test_daily_by_default_auto_opt_in_and_cancel_survive_restart(self):
        s = self.subject
        await s.tick()
        self.assertFalse(s.status()["auto"])
        self.assertEqual(s.status()["phase"], "available")
        self.assertEqual(s.status()["latest"]["notes"], RELEASE["notes"])
        self.assertEqual(self.claim(), {})
        await self.start().tick()
        self.latest.assert_called_once()
        s.write(checked=time.time() - sw.DAY)
        await s.tick()
        self.assertEqual(self.latest.call_count, 2)
        await s.change(AUTO)
        self.assertEqual(self.start().status()["phase"], "waiting")
        await s.change(dict(action="cancel"))
        again = self.start()
        await again.check()
        self.assertEqual(again.status()["phase"], "available")
        self.assertFalse(again.status()["failed"])
        with self.assertRaises(Exception):
            await again.change(dict(action="install", version="0.25.0"))

    async def test_switch_double_checks_and_rollback_stops_automatic_retry(self):
        s = self.subject
        await s.check()
        self.reason = "正在发送打印任务"
        await s.change(INSTALL)
        self.assertEqual(self.claim(), {})
        self.assertEqual(s.status()["reason"], self.reason)
        self.reason = ""
        lease = self.claim()["lease"]
        self.assertEqual(self.claim(), {})
        self.reason = "正在发送打印任务"
        self.assertEqual(s.worker(dict(action="switch", lease=lease, target=TARGET)), {"ready": False})
        self.assertFalse(s.switching)
        s.worker(dict(action="failed", lease=lease))
        self.assertEqual(s.status()["phase"], "waiting")
        self.reason = ""
        claim = self.claim()
        self.assertNotEqual(lease, claim["lease"])
        self.assertEqual(s.worker(dict(action="switch", lease=lease, target=TARGET)), {})
        self.assertTrue(s.worker(dict(action="switch", lease=claim["lease"], target=TARGET))["ready"])
        self.assertTrue(s.switching)
        self.assertIsNone(self.start(TARGET).status()["latest"])
        old = self.start()
        self.assertTrue(old.status()["failed"])
        await old.change(AUTO)
        await old.check()
        self.assertEqual(old.status()["phase"], "available")
        self.assertTrue(old.status()["failed"])

    async def test_activity_holds_entire_stream_and_new_writes_are_deferred(self):
        s = self.subject
        await s.check()
        await s.change(INSTALL)
        scope = dict(type="http", method="GET", path="/manage/files/library/abc/1/download")
        async def background(*_):
            self.assertTrue(s.ready())
        await s.dispatch(scope, None, None, background)
        for path in ("/manage/files/stage", "/manage/mesh/peer/node/manage/reprint/prepare"):
            await s.dispatch(scope | dict(method="POST", path=path), None, None, background)
        async def stream(*_):
            self.assertEqual(self.claim(), {})
            await asyncio.sleep(0)
            self.assertEqual(s.transfers, 1)
        for path in ("/manage/reprint/start", "/manage/jobs/photo/start",
                     "/mesh/v1/manage/reprint/start", "/manage/mesh/peer/node/manage/jobs/photo/start"):
            await s.dispatch(scope | dict(method="POST", path=path), None, None, stream)
        self.assertEqual(s.transfers, 0)
        lease = self.claim()["lease"]
        self.assertTrue(s.worker(dict(action="switch", lease=lease, target=TARGET))["ready"])
        events = []
        async def send(event):
            events.append(event)
        for path in ("/mcp", "/mesh/v1/manage/jobs/upload", "/manage/reprint/start"):
            events.clear()
            await s.dispatch(scope | dict(method="POST", path=path), None, send, stream)
            self.assertEqual(events[0]["status"], 503)

    async def test_worker_private_socket_token_and_no_mesh_right_to_update(self):
        s = self.subject
        admin = FastAPI()
        s.install(admin)
        await s.check()
        await s.change(INSTALL)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin)) as http:
            good = {"X-Labtender-Worker": s.secret}
            for port, headers, code in ((8080, good, 403), (8081, {}, 403), (8081, good, 200)):
                res = await http.post(f"http://127.0.0.1:{port}"+client.WORKER, headers=headers,
                                      json=dict(action="claim"))
                self.assertEqual(res.status_code, code)
            self.assertEqual(res.json()["target"], TARGET)
        self.assertFalse(mesh.permitted("POST", client.WORKER))
        self.assertFalse(mesh.permitted("POST", sw.API))

    async def test_interrupted_worker_never_spins_or_discards_pending_on_busy(self):
        s = self.subject
        await s.change(AUTO)
        await s.check()
        self.assertTrue(s.ready())
        with patch.object(sw, "launch_linux") as launch:
            await s.tick()
            launch.assert_called_once()
        self.claim()
        s.launched -= sw.LEASE_SECONDS+1
        await s.tick()
        self.assertTrue(s.status()["failed"])
        self.assertEqual(s.status()["phase"], "available")

    def test_queue_is_not_a_pending_launch(self):
        job = Object(saving=None, inflight=None)
        printer = Object(job=job, snapshot=lambda: dict(kind="3d", id="test", online=True, state="IDLE",
                                                        printQueue={"items":[{"id":123}]}))
        jobs = Object(printers=[printer], history=Object(error=None, pending=[], reprint_pending=lambda device: False), busy=set(), lock=asyncio.Lock(),
                      tickets={}, uploads=Object(items={}))
        mcp = Object(uploads=Object(pending={}))
        state = Object(bed_sampler=Object(tasks={}), reprints=jobs)
        check = lambda: sw.busy(state, mcp, lambda: True)
        self.assertFalse(check())
        jobs.busy.add("test")
        self.assertTrue(check())
        jobs.busy.clear()
        mcp.uploads.pending["upload"] = True
        state.bed_sampler.tasks["capture"] = True
        state.replication = Object(transferring=True)
        state.plugins = Object(pending=True)
        jobs.history.pending.append("terminal event")
        jobs.history.reprint_pending = lambda device: True
        jobs.tickets[1] = Object(expires=time.monotonic()+100)
        jobs.uploads.items["x"] = (None, time.monotonic()+567)
        job.inflight = Object(done=lambda: False)
        for status in ("RUNNING", "PAUSE", "PREPARE", "UNKNOWN"):
            printer.snapshot = lambda: dict(kind="3d", online=False, state=status)
            self.assertFalse(sw.busy(state, mcp, lambda: False))
            self.assertTrue(sw.device_block([printer.snapshot()]))  # unchanged training gate

class WindowsOverlay(unittest.TestCase):
    """Run real bootstrap control flow against a disposable SCM and service image."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = root
        image = root / "app"
        image.mkdir()
        (image / "VERSION").write_text(TARGET)
        data = root / "data"
        data.mkdir()
        self.payload = {k:os.urandom(40) for k in (
            "config.json", "node.json", "mesh.json", "print-history.sqlite3", "photo.jpg")}
        for key, value in self.payload.items():
            (data / key).write_bytes(value)
        self.active = {"Labtender", "LabtenderNetwork"}
        self.started, self.stopped = [], []
        self.env = self.enterContext(patch.dict(os.environ, {"LABTENDER_DEMO":"1"}))
        os.environ.pop("LABTENDER_UPGRADE_LEASE", None)
        self.enterContext(patch.dict(sys.modules, {
            "pywintypes":Mock(), "win32service":Object(SERVICE_STOPPED=1, SERVICE_RUNNING=4),
            "win32serviceutil":Object(StartService=self.started.append, WaitForServiceStatus=Mock(),
                                      QueryServiceStatus=lambda _: (0, 4)),
            "serve":Object(app=Object(version=TARGET)), "tailnet":Object(ROOT=image),
            "updater":Object(ROOT=image), "service":Object(ROOT=image),
        }))
        spec = importlib.util.spec_from_file_location("win_boot", package.ROOT/"deploy/windows/bootstrap.py")
        b = self.b = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(b)
        b.ROOT = b.APP = image
        b.BASE = root
        b.DATA = data
        b.NETWORK = root / "network"
        b.installed = self.active.__contains__
        b.stop = self.stopped.append
        b.firewall = Mock()
        def command(exe, verb, key, *_):
            if exe == "sc" and verb == "create":
                self.active.add(key)
            if exe == "sc" and verb == "delete":
                self.active.remove(key)
        b.run = Mock(side_effect=command)
        self.enterContext(patch.object(b.subprocess, "run"))
        self.http = Mock()
        b.build_opener = Mock(return_value=self.http)
        self.watch = self.enterContext(patch.object(client, "before_stop", return_value=True))

    def assert_kept(self):
        for key, value in self.payload.items():
            self.assertEqual((self.root / "data" / key).read_bytes(), value)

    def test_first_overlay_during_print_protects_send(self):
        b = self.b
        self.http.open.side_effect = [reply(b'[{"state":"SENDING"}]'),
                                      reply(b'[{"state":"RUNNING","kind":"3d","online":true}]'), reply(json.dumps(dict(status="ok",version=TARGET)).encode()),
                                      reply(b'<script src="/assets/index.js"></script>'),
                                      reply(json.dumps(dict(current=TARGET, supported=True)).encode())]
        with self.assertRaises(RuntimeError):
            b.preflight()
        self.assertFalse(self.stopped)
        b.preflight()
        self.watch.assert_not_called()
        self.assertNotIn(b.UPDATER, self.stopped)
        b.install()
        self.assertEqual(self.started, [b.READER, b.SERVICE, b.UPDATER])
        self.assertIn(b.UPDATER, self.active)
        self.assertRegex(json.loads((b.NETWORK / client.KEY).read_text()), client.SHA)
        self.assert_kept()
        os.environ["LABTENDER_UPGRADE_LEASE"] = "f" * 64
        self.stopped.clear()
        self.watch.return_value = False
        with self.assertRaises(RuntimeError):
            b.preflight()
        self.watch.assert_called_with(TARGET, "f" * 64)
        self.assertFalse(self.stopped)
        self.watch.return_value = True
        b.preflight()
        self.assertCountEqual(self.stopped, [b.READER, b.SERVICE, b.UPDATER])
        self.assert_kept()

    def test_failed_health_cleans_new_helper_before_prior_service_restore(self):
        b = self.b
        self.http.open.side_effect = [reply(json.dumps(dict(status="error",version=TARGET)).encode())]
        with self.assertRaisesRegex(RuntimeError,"mismatch"):
            b.install()
        self.assertNotIn(b.UPDATER, self.active)
        self.assertCountEqual(self.stopped, [b.READER, b.SERVICE, b.UPDATER])
        self.assert_kept()
        script=(package.ROOT/"deploy/windows/installer.nsi").read_text()
        self.assertLess(script.index("!insertmacro move app next failed"),
                        script.index("!insertmacro move previous app failed"))
        self.assertIn("!insertmacro maintenance app install",script.split("restart:")[1].split("failed:")[0])

    def test_broken_dashboard_or_unavailable_worker_also_restores_prior_image(self):
        for cause in ("dashboard", "worker"):
            with self.subTest(cause):
                self.stopped.clear()
                self.http.open.side_effect = [
                    reply(json.dumps(dict(status="ok", version=TARGET)).encode()),
                    reply(b"broken" if cause == "dashboard" else b"/assets/index.js"),
                    reply(json.dumps(dict(current=TARGET, supported=False)).encode()),
                ]
                with self.assertRaisesRegex(RuntimeError, "unavailable"):
                    self.b.install()
                self.assertNotIn(self.b.UPDATER, self.active)
                self.assertCountEqual(self.stopped, list(self.b.SERVICES))
                self.assert_kept()

    def test_update_service_executes_only_protected_verified_installer(self):
        package_file = self.root / "download.exe"
        package_file.write_bytes(DATA)
        with patch.object(updater, "BASE", self.root), patch.object(
            updater.subprocess, "CREATE_NO_WINDOW", 0, create=True
        ), patch.object(updater.subprocess, "Popen") as run:
            updater.install(package_file, TARGET, "2"*64, Object(wait=lambda _: True))
        exe = self.root / "LabtenderUpdate.exe"
        self.assertEqual(exe.read_bytes(), DATA)
        self.assertEqual(run.call_args.args[0], [str(exe),"/S"])
        self.assertEqual(run.call_args.kwargs["env"]["LABTENDER_UPGRADE_LEASE"], "2"*64)
