"""Deployment runs against temporary host directories, never the user's systemd."""
import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase, mock

from deploy import host, package
from plugins.labtender.skills.deploy.scripts import fetch


class ReleaseTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.root / "out"
        self.version = json.loads((package.ROOT / "package.json").read_bytes())["version"]
        self.name = f"labtender-{self.version}.tar.gz"
        self.tag = "v" + self.version
        data = b"test release"
        self.data = data
        self.asset = dict(name=self.name, digest="sha256:" + hashlib.sha256(data).hexdigest(),
                          state="uploaded", size=len(data),
                          browser_download_url=f"https://github.com/{fetch.REPO}/releases/download/{self.tag}/{self.name}")
        self.release = dict(tag_name=self.tag, prerelease=False, draft=False, assets=[self.asset])

    def download(self, version="latest", content=None):
        with mock.patch.object(fetch, "read", side_effect=[
            json.dumps(self.release).encode(), self.data if content is None else content
        ]):
            return fetch.fetch(version, self.out)

    def test_stable_download_verifies_and_never_overwrites(self):
        receipt = self.download(self.tag)
        self.assertEqual(receipt["version"], self.version)
        self.assertEqual(receipt["tag"], self.tag)
        self.assertEqual(Path(receipt["file"]).read_bytes(), self.data)
        with self.assertRaises(FileExistsError):
            self.download()
        self.assertEqual(list(self.out.iterdir()), [self.out / self.name])

    def test_reject_release_substitution_and_corruption(self):
        for bad in ("main", "../main", "v1.2.3-beta", "v1.2.3"):
            with self.assertRaises(ValueError):
                self.download(bad)
        for flag in ("draft", "prerelease"):
            with mock.patch.dict(self.release, {flag: True}), self.assertRaises(ValueError):
                self.download()
        for key, value in (("digest", None), ("size", 100), ("state", "pending"),
                           ("browser_download_url", "https://example.invalid/wrong")):
            with mock.patch.dict(self.asset, {key: value}), self.assertRaises(ValueError):
                self.download()
        with self.assertRaises(ValueError):
            self.download(content=b"test changed")
        self.assertFalse(self.out.exists())

    def test_host_archive_is_reproducible_and_excludes_runtime_files(self):
        if not (package.ROOT / "dist/assets/labtender-mcp.zip").exists():
            self.skipTest("Build the frontend and packaged plugin before this integration test")
        source = self.root / "source"
        import shutil
        for path in list(package.payload(package.ROOT)) + [
            "package.json", "package-lock.json", "plugins/labtender/plugin.json",
            "plugins/labtender/.codex-plugin/plugin.json", "plugins/labtender/skills/deploy/SKILL.md",
            "plugins/labtender/skills/deploy/scripts/fetch.py",
        ]:
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(package.ROOT / path, source / path)
        for name in ("node.json", "agent_mcp/config.json", "printer.cer", "deploy/example.json",
                     "extra.py", "dist/private.3mf", "dist/assets/photo.jpg", "dist/assets/other.js",
                     "dist/assets/private-12345678.js"):
            (source / name).write_text("private fixture")
        sha = "a" * 40
        checksums = package.build(source, self.out, sha)
        self.assertEqual(checksums, package.build(source, self.out, sha))
        with tarfile.open(self.out / self.name) as bundle:
            for member in bundle:
                self.assertTrue(member.isfile())
                path = Path(member.name)
                self.assertEqual(path.parts[0], "labtender-" + self.version)
                self.assertNotIn("..", path.parts)
                data = bundle.extractfile(member).read()
                self.assertNotEqual(data, b"private fixture")
                target = self.root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        installed = self.root / ("labtender-" + self.version)
        self.assertEqual(host.manifest(installed)["commit"], sha)
        settings, = (installed / "dist/assets").glob("DashboardSettings-*.js")
        self.assertTrue(settings.read_bytes())
        (source / "dist/assets" / settings.name).unlink()
        with self.assertRaisesRegex(ValueError, "Missing asset referenced by"):
            package.payload(source)
        shutil.copyfile(settings, source / "dist/assets" / settings.name)
        (installed / "app.py").write_text("tampered")
        with self.assertRaises(ValueError):
            host.manifest(installed)
        (source / "serve.py").unlink()
        (source / "serve.py").symlink_to(source / "extra.py")
        with self.assertRaises(ValueError):
            package.build(source, self.out, sha)


class ReadinessTests(TestCase):
    def test_only_timeouts_have_a_retryable_exit_code(self):
        import httpx
        from deploy import verify
        nested = ExceptionGroup("context exit", [TimeoutError(), ExceptionGroup("transport", [httpx.ReadTimeout("")])])
        mixed = ExceptionGroup("probe", [nested, ValueError("Unexpected MCP endpoint or permissions")])
        for failure, expected in ((TimeoutError(), 75), (nested, 75), (mixed, 1), (ValueError(), 1)):
            out = io.StringIO()
            with (self.subTest(failure=type(failure)), redirect_stdout(out), redirect_stderr(io.StringIO()),
                  mock.patch("sys.argv", ["verify.py", "1.0.0"]),
                  mock.patch.object(verify, "verify", side_effect=failure),
                  self.assertRaises(SystemExit) as caught):
                verify.main()
            self.assertEqual(caught.exception.code, expected)
            self.assertNotIn("read OK", out.getvalue())

    def test_probe_must_finish_teardown_before_reporting_success(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace as Info
        from deploy import verify

        @asynccontextmanager
        async def session(*args, **kwargs):
            client = mock.AsyncMock()
            client.initialize.return_value = Info(serverInfo=Info(name="labtender-mcp"))
            client.list_tools.return_value = Info(tools=[Info(name="list_devices")])
            client.call_tool.return_value = Info(isError=False, structuredContent=dict(mode="read", demo=False, devices=[]))
            yield client
            raise TimeoutError("shutdown")

        response = mock.Mock(text="/assets/app.js")
        response.raise_for_status.return_value = response
        response.json.return_value = dict(status="ok", version="1.0.0", current="1.0.0", supported=True)
        out = io.StringIO()
        with (redirect_stdout(out), redirect_stderr(io.StringIO()), mock.patch("sys.argv", ["verify.py", "1.0.0"]),
              mock.patch.object(verify.httpx, "AsyncClient") as http,
              mock.patch.object(verify, "streamable_http_client") as stream,
              mock.patch.object(verify, "ClientSession", session), self.assertRaises(SystemExit) as caught):
            http.return_value.__aenter__.return_value.get.return_value = response
            stream.return_value.__aenter__.return_value = (None, None, None)
            verify.main()
        self.assertEqual(caught.exception.code, 75)
        self.assertEqual(out.getvalue(), "")

    def test_only_verifier_timeouts_are_retryable(self):
        with (mock.patch("http.client.HTTPConnection") as http, mock.patch.object(host, "system") as system,
              mock.patch.object(host.subprocess, "run") as probe):
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"status":"ok","version":"1.0.0"}'
            for failure, error in ((subprocess.CalledProcessError(75, "verify"), host.ProbeTimeout),
                                   (subprocess.TimeoutExpired("verify", 30), host.ProbeTimeout),
                                   (subprocess.CalledProcessError(1, "verify"), subprocess.CalledProcessError)):
                probe.side_effect = failure
                with self.assertRaises(error):
                    host.ready("1.0.0")
            system.side_effect = subprocess.TimeoutExpired("systemctl", 60)
            with self.assertRaises(subprocess.TimeoutExpired):
                host.ready("1.0.0")
            self.assertEqual(probe.call_count, 3)


class HostTests(TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.multiple(
            host, BASE=root, RELEASES=root / "releases", DATA=root / "config",
            UNIT=root / "labtender.service", PRIOR=root / "previous-version",
        ))
        self.system = self.enterContext(mock.patch.object(host, "system"))
        self.ready = self.enterContext(mock.patch.object(host, "ready"))
        host.DATA.mkdir()
        (host.DATA / "config.json").write_text('{"private": true}')
        self.db = host.DATA / "print-history.sqlite3"
        self.db.write_bytes(b"queue before upgrade")
        self.old = "0.19.0"
        self.new = "0.20.0"
        host.UNIT.write_bytes(host.unit_bytes(self.old))

    def test_private_network_and_read_only_empty_defaults(self):
        rows = [dict(ifname="eth0", flags=["UP"], addr_info=[
            dict(family="inet", local="192.168.1.2", prefixlen=24)])]
        net = "192.168.1.0/24"
        config = host.initial_config("eth0", net, "printer.local", rows)
        self.assertEqual(config["devices"], [])
        self.assertFalse(config["lan_management"])
        self.assertEqual(config["hosts"], ["printer.local"])
        for interface, subnet, name in (
            ("lo", net, None), ("eth1", net, None), ("tailscale0", net, None),
            ("eth0", "192.168.0.0/16", None), ("eth0", net, "test.net"),
            ("eth0", "0.0.0.0/0", None), ("eth0", "192.168.1.1/24", None),
        ):
            with self.assertRaises(ValueError):
                host.initial_config(interface, subnet, name, rows)

    def test_only_recognizes_stock_and_managed_units(self):
        self.system.return_value = f"LoadState=loaded\nFragmentPath={host.UNIT}\nDropInPaths=\n"
        self.assertEqual(host.installed(), self.old)
        host.UNIT.write_bytes(host.unit_bytes("manual"))
        self.assertEqual(host.installed(), "manual")
        with mock.patch.object(host, "system", return_value=self.system.return_value + "DropInPaths=custom.conf\n"):
            with self.assertRaises(ValueError):
                host.installed()
        host.UNIT.write_bytes(b"custom")
        with self.assertRaises(ValueError):
            host.installed()

    def test_two_switches_keep_latest_queue_and_private_backups(self):
        host.switch(self.old, self.new)
        self.assertEqual(host.PRIOR.read_text(), self.old)
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.new))
        self.db.write_bytes(b"newer queue")
        host.switch(self.new, self.old)
        self.assertEqual(self.db.read_bytes(), b"newer queue")
        self.assertEqual(host.PRIOR.read_text(), self.new)
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.old))
        copies = list((host.BASE / "backups").iterdir())
        self.assertTrue(all(folder.stat().st_mode & 0o077 == 0 for folder in copies))
        self.assertCountEqual([(folder / "data" / self.db.name).read_bytes() for folder in copies],
                              [b"queue before upgrade", b"newer queue"])

    def test_failed_activation_restores_only_the_previous_service(self):
        self.ready.side_effect = [None, ValueError("failed health"), None]
        host.PRIOR.write_text("manual")
        with self.assertRaisesRegex(ValueError, "failed health"):
            host.switch(self.old, self.new)
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.old))
        self.assertEqual(host.PRIOR.read_text(), "manual")
        self.assertEqual(self.ready.call_args_list[-1], mock.call(self.old))
        self.assertEqual(self.db.read_bytes(), b"queue before upgrade")

    def test_cold_probe_retries_once_without_reinstall_or_service_restart(self):
        self.ready.side_effect = [None, host.ProbeTimeout(), None]
        with mock.patch.object(host.time, "sleep") as wait:
            host.switch(self.old, self.new)
        wait.assert_called_once_with(60)
        self.assertEqual(self.ready.call_args_list, [mock.call(self.old), mock.call(self.new), mock.call(self.new)])
        self.assertEqual(self.system.call_args_list.count(mock.call("start", host.UNIT.name)), 1)
        self.assertEqual(len(list((host.BASE / "backups").iterdir())), 1)
        self.assertEqual(host.PRIOR.read_text(), self.old)
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.new))
        self.assertEqual(self.db.read_bytes(), b"queue before upgrade")

    def test_cold_probe_second_failure_still_rolls_back(self):
        self.ready.side_effect = [None, host.ProbeTimeout(), host.ProbeTimeout(), None]
        with mock.patch.object(host.time, "sleep") as wait, self.assertRaises(host.ProbeTimeout):
            host.switch(self.old, self.new)
        wait.assert_called_once_with(60)
        self.assertEqual(self.ready.call_args_list, [mock.call(self.old), mock.call(self.new),
                                                    mock.call(self.new), mock.call(self.old)])
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.old))
        self.assertFalse(host.PRIOR.exists())
        self.assertEqual(self.db.read_bytes(), b"queue before upgrade")

    def test_preflight_timeout_never_switches_or_retries(self):
        self.ready.side_effect = host.ProbeTimeout()
        with mock.patch.object(host.time, "sleep") as wait, self.assertRaises(host.ProbeTimeout):
            host.switch(self.old, self.new)
        self.ready.assert_called_once_with(self.old)
        self.system.assert_not_called()
        wait.assert_not_called()

    def test_failed_backup_does_not_replace_unit(self):
        with mock.patch.object(host, "snapshot", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                host.switch(self.old, self.new)
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.old))
        self.assertNotIn(mock.call(self.new), self.ready.call_args_list)
        self.system.assert_any_call("start", host.UNIT.name)

    def test_broken_service_can_roll_back_without_passing_old_health(self):
        host.switch(self.new, self.old, rollback=True)
        self.ready.assert_called_once_with(self.old)

    def test_failed_install_is_resumable_but_cannot_replace_edited_config(self):
        from types import SimpleNamespace
        args = SimpleNamespace(action="install", interface="eth0", lan="192.168.1.0/24",
                               host=None, wheelhouse=None)
        addresses = [dict(ifname="eth0", flags=["UP"], addr_info=[
            dict(family="inet", local="192.168.1.2", prefixlen=24)])]
        self.enterContext(mock.patch.object(host, "check_host", return_value=None))
        self.enterContext(mock.patch.object(host, "installed", return_value=None))
        self.enterContext(mock.patch.object(host, "prepare"))
        self.enterContext(mock.patch.object(host.socket, "socket"))
        self.enterContext(mock.patch.object(host.subprocess, "check_output", return_value=json.dumps(addresses)))
        self.enterContext(mock.patch.object(host, "DATA", host.BASE / "fresh"))
        config = host.DATA / "config.json"
        host.UNIT.unlink()
        self.ready.side_effect = [ValueError("could not activate"), None]
        with self.assertRaises(ValueError):
            host.deploy(args, dict(version=self.old))
        self.assertFalse(host.UNIT.exists())
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        original = config.read_bytes()
        config.write_text("{}")
        with self.assertRaisesRegex(ValueError, "private data"):
            host.deploy(args, dict(version=self.old))
        self.assertEqual(config.read_text(), "{}")
        config.write_bytes(original)
        host.deploy(args, dict(version=self.old))
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes(self.old))
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse((host.BASE / ".install-pending").exists())

    def test_never_adopt_manual_unit_implicitly(self):
        from types import SimpleNamespace
        args = SimpleNamespace(action="upgrade", adopt=False)
        with mock.patch.object(host, "check_host", return_value="manual"):
            with self.assertRaisesRegex(ValueError, "--adopt"):
                host.deploy(args, dict(version=self.old))
        self.system.assert_not_called()


class PackagedDashboard(TestCase):
    def test_empty_live_dashboard_from_release_serves_read_only_mcp(self):
        import asyncio
        import os
        import socket
        import subprocess
        import sys
        import time

        import httpx
        from deploy.verify import verify
        if not (package.ROOT / "dist/assets/labtender-mcp.zip").exists():
            self.skipTest("Build the frontend and packaged plugin first")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, content in package.payload(package.ROOT).items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        config = root / ".config/labtender/config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps(dict(interface="test", lan="192.168.1.0/24",
                                          hosts=[], devices=[], lan_management=False)))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            child = subprocess.Popen([
                sys.executable, "-m", "uvicorn", "app:app", "--fd", str(sock.fileno()),
                "--no-proxy-headers", "--log-level", "error",
            ], cwd=root, env={"HOME": str(root), "PATH": os.defpath}, pass_fds=(sock.fileno(),))
            try:
                with httpx.Client(trust_env=False, timeout=2) as client:
                    for _ in range(100):
                        self.assertIsNone(child.poll(), "packaged server exited during startup")
                        try:
                            if client.get(url + "/healthz").is_success:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.1)
                    self.assertEqual(client.get(url + "/api/v1/access").json(), {"manage": True})
                    self.assertEqual(client.get(url + "/api/v1/devices").json(), [])
                version = json.loads((package.ROOT / "package.json").read_bytes())["version"]
                asyncio.run(asyncio.wait_for(verify(url, version), 15))
            finally:
                child.terminate()
                child.wait(timeout=20)


class RetentionTests(TestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.multiple(
            host, BASE=root, RELEASES=root / "releases", DATA=root / "config",
            UNIT=root / "labtender.service", PRIOR=root / "previous-version",
        ))
        self.enterContext(mock.patch.object(host, "system"))
        self.enterContext(mock.patch.object(host, "allow_switch"))
        self.enterContext(mock.patch.object(host, "prepare"))
        self.ready = self.enterContext(mock.patch.object(host, "ready"))
        self.enterContext(mock.patch.object(host, "check_host", return_value="1.0.1"))
        self.enterContext(mock.patch.object(host, "installed", side_effect=["1.0.1", "1.0.2"]))
        host.UNIT.write_bytes(host.unit_bytes("1.0.1"))
        host.DATA.mkdir()
        self.config = host.DATA / "config.json"
        self.config.write_text('{"old":true}')
        self.old = host.snapshot()
        self.config.write_text('{"new":true}')
        for version in ["1.0.0", "1.0.1", "1.0.2"]:
            dest = host.RELEASES / version
            files = {}
            for name in ("serve.py", "app.py", "requirements.txt", "deploy/host.py", "deploy/verify.py",
                         "deploy/labtender.service", "dist/index.html", "dist/assets/labtender-mcp.zip",
                         "venv/bin/python"):
                (dest / name).parent.mkdir(parents=True, exist_ok=True)
                (dest / name).write_bytes(b"x")
                files[name] = hashlib.sha256(b"x").hexdigest()
            (dest / "RELEASE.json").write_text(json.dumps(dict(version=version, files=files, commit="a"*40)))
        self.args = SimpleNamespace(action="upgrade", wheelhouse=None, scheduled=None)

    def run_upgrade(self):
        host.deploy(self.args, {"version": "1.0.2"})

    def test_scheduled_retains_exact_snapshot_and_skips_links_and_unknowns(self):
        self.args.scheduled = "test"
        (host.RELEASES / "0.0.1").symlink_to(host.DATA)
        (host.RELEASES / "0.0.2").mkdir()
        (self.old.parent / "notes").mkdir()
        (self.old.parent / "20200101-000000-aaaaaaaa").symlink_to(host.DATA)
        self.run_upgrade()
        self.assertFalse((host.RELEASES / "1.0.0").exists())
        self.assertFalse(self.old.exists())
        self.assertCountEqual([p.name for p in host.RELEASES.iterdir()], ["0.0.1","0.0.2","1.0.1","1.0.2"])
        copies = [p for p in self.old.parent.iterdir() if (p / "data").is_dir()]
        self.assertEqual(len(copies), 1)
        self.assertEqual((copies[0] / "data/config.json").read_text(), '{"new":true}')
        self.assertTrue((self.old.parent / "notes").exists())
        self.assertTrue((self.old.parent / "20200101-000000-aaaaaaaa").is_symlink())
        self.assertEqual(host.PRIOR.read_text(), "1.0.1")

    def test_failed_health_never_prunes(self):
        self.ready.side_effect = [None, ValueError("failed"), None]
        with self.assertRaises(ValueError):
            self.run_upgrade()
        self.assertTrue(self.old.is_dir())
        self.assertTrue((host.RELEASES / "1.0.0").exists())

    def test_cleanup_error_does_not_undo_activation(self):
        with mock.patch.object(host.shutil, "rmtree", side_effect=PermissionError) as remove:
            self.run_upgrade()
            self.assertEqual(remove.call_count, 2)
        self.assertEqual(host.UNIT.read_bytes(), host.unit_bytes("1.0.2"))
        self.assertTrue(self.old.exists())

    def test_damaged_rollback_keeps_all_copies(self):
        (host.RELEASES / "1.0.1/app.py").write_bytes(b"changed")
        self.run_upgrade()
        self.assertTrue(self.old.exists())
        self.assertTrue((host.RELEASES / "1.0.0").exists())

    def test_successive_manual_upgrades_keep_one_snapshot(self):
        self.run_upgrade()
        self.config.write_text('{"next":true}')
        dest = host.RELEASES / "1.0.3"
        host.shutil.copytree(host.RELEASES / "1.0.2", dest)
        marker = dest / "RELEASE.json"
        marker.write_text(marker.read_text().replace("1.0.2", "1.0.3"))
        with mock.patch.object(host, "check_host", return_value="1.0.2"), \
             mock.patch.object(host, "installed", side_effect=["1.0.2", "1.0.3"]):
            host.deploy(self.args, {"version": "1.0.3"})
        self.assertCountEqual([p.name for p in host.RELEASES.iterdir()], ["1.0.2", "1.0.3"])
        saved, = self.old.parent.iterdir()
        self.assertEqual((saved / "data/config.json").read_text(), '{"next":true}')
        self.assertEqual(host.PRIOR.read_text(), "1.0.2")
