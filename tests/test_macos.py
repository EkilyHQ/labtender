"""No login-item registrations, production databases or network discovery."""

import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

import release_update
import software_update
from deploy.macos import mac_node as mac


class Bundle(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_mac_artifacts_and_worker_detection(self):
        self.assertEqual(release_update.asset_name("1.0.1", "macos-arm64"), "Labtender-1.0.1-macos-arm64.zip")
        root = self.temp / "Labtender.app/Contents/Resources/host"
        root.mkdir(parents=True)
        with (
            patch.object(release_update, "ROOT", root),
            patch.object(sys, "platform", "darwin"),
            patch("platform.machine", return_value="arm64"),
        ):
            self.assertIsNone(software_update.installed_platform("1.0.0"))
            (root / "mac_node.py").touch()
            (root / "RELEASE.json").write_text('{"version":"1.0.0","localTest":true}')
            self.assertIsNone(software_update.installed_platform("1.0.0"))
            (root / "RELEASE.json").write_text('{"version":"1.0.0","localTest":false}')
            self.assertEqual(software_update.installed_platform("1.0.0"), "macos-arm64")

    def test_staged_application_requires_the_publisher_architecture_and_notarization(self):
        path = self.temp / "Labtender.app"
        for relative in (mac.PYTHON, mac.ENTRY, mac.BINARY):
            (path / relative).parent.mkdir(parents=True, exist_ok=True)
            (path / relative).touch()
        manifest = (path / mac.ENTRY).with_name("RELEASE.json")
        info = path / "Contents/Info.plist"
        meta = dict(CFBundleIdentifier=mac.IDENTITY, CFBundleExecutable="Labtender",
                    CFBundleVersion="1.0.1", CFBundleShortVersionString="1.0.1", CFBundlePackageType="APPL")
        release = dict(version="1.0.1", localTest=False, platform=mac.TARGET)
        info.write_bytes(plistlib.dumps(meta))
        run = self.enterContext(patch.object(mac.subprocess, "run"))
        for bad in (dict(platform="other"), dict(version="1.0.0"), dict(localTest=True), dict(localTest=None)):
            manifest.write_text(json.dumps(release | bad))
            with self.assertRaises(ValueError):
                mac.verify_release(path, "1.0.1", incoming=True)
        manifest.write_text(json.dumps(release))
        for field in meta:
            info.write_bytes(plistlib.dumps(meta | {field: "other"}))
            with self.assertRaises(ValueError):
                mac.verify_release(path, "1.0.1", incoming=True)
        info.write_bytes(plistlib.dumps(meta))
        run.assert_not_called()
        mac.verify_release(path, "1.0.1", incoming=True)
        verify, assess = run.call_args_list
        args = verify.args[0]
        self.assertEqual(args[0], "/usr/bin/codesign")
        self.assertIn("--strict", args)
        self.assertIn("--deep", args)
        requirement = next(s for s in args if str(s).startswith("-R="))
        for value in ("anchor apple generic", "1.2.840.113635.100.6.1.13", mac.TEAM, mac.IDENTITY, "and notarized"):
            self.assertIn(value, requirement)
        self.assertEqual(assess.args[0][0], "/usr/sbin/spctl")
        self.assertTrue(verify.kwargs["check"] and assess.kwargs["check"])
        for replies in ([subprocess.CalledProcessError(1, "codesign")],
                        [None, subprocess.CalledProcessError(1, "spctl")]):
            run.side_effect = replies
            with self.assertRaises(subprocess.CalledProcessError):
                mac.verify_release(path, "1.0.1", incoming=True)

    def test_candidate_cannot_start_until_verified(self):
        worker = object.__new__(mac.Supervisor)
        worker.app = self.temp / "Labtender.app"
        worker.current = "1.0.0"
        with (patch.object(mac, "verify_release", side_effect=[None, ValueError("Untrusted")]),
              patch.object(mac, "unpack", return_value=worker.app),
              patch.object(mac, "swap") as swap,
              patch.object(mac.subprocess, "run") as invoke,
              patch.object(mac, "stop") as stop):
            with self.assertRaises(ValueError):
                worker.install(None, "1.0.0", "lease")
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                worker.install(None, "1.0.1", "lease")
            invoke.assert_not_called()
            stop.assert_not_called()
            swap.assert_not_called()

    def test_only_regular_entries_in_bundle(self):
        for name in (
            "Labtender.app/Contents/../../other",
            "/tmp/bad",
            "Other.app/Contents/bad",
            "Labtender.app/Contents/link",
            "Labtender.app/Contents/a\\b",
        ):
            package = io.BytesIO()
            with zipfile.ZipFile(package, "w") as z:
                info = zipfile.ZipInfo(name)
                info.external_attr = (0o120777 if name.endswith("link") else 0o100644) << 16
                z.writestr(info, b"bad")
            with self.assertRaises(ValueError):
                mac.unpack(package, self.temp)
        self.assertFalse(list(self.temp.iterdir()))

    def test_busy_refuses_switch_and_failed_health_rolls_back(self):
        root = self.temp / "Labtender.app"
        root.mkdir()
        self.enterContext(
            patch.object(mac, "bundle_version", side_effect=lambda p: "1.0.0" if p == root else "1.0.1")
        )
        self.enterContext(patch.object(mac, "verify_release"))
        self.enterContext(patch.object(mac.subprocess, "run"))
        self.enterContext(patch.object(mac, "unpack", side_effect=lambda _, parent: parent / root.name))
        gate = self.enterContext(patch.object(mac.release, "before_stop", return_value=False))
        swap = self.enterContext(patch.object(mac, "swap"))
        stop = self.enterContext(patch.object(mac, "stop"))
        worker = mac.Supervisor(root, None)
        worker.install(None, "1.0.1", "lease")
        swap.assert_not_called()
        stop.assert_not_called()
        gate.return_value = True
        with patch.object(worker, "start", side_effect=[RuntimeError("health"), None]) as start:
            with self.assertRaisesRegex(RuntimeError, "health"):
                worker.install(None, "1.0.1", "lease")
            self.assertEqual(worker.current, "1.0.0")
            self.assertEqual(start.call_count, 2)
            self.assertEqual(swap.call_count, 2)
            self.assertEqual(swap.call_args_list[0], swap.call_args_list[1])

    @unittest.skipUnless(sys.platform == "darwin", "Requires renamex_np")
    def test_atomic_install_keeps_existing_backup_when_busy_or_unhealthy(self):
        app = self.temp / "Labtender.app"

        def stage(path, version):
            path.mkdir()
            (path / "version").write_text(version)
            return path

        def read(path):
            return (path / "version").read_text()

        stage(app, "1.0.1")
        self.enterContext(patch.object(mac, "bundle_version", side_effect=read))
        trust = self.enterContext(patch.object(mac, "verify_release"))
        self.enterContext(patch.object(mac, "unpack", side_effect=lambda v, p: stage(p / app.name, v)))
        self.enterContext(patch.object(mac.subprocess, "run"))
        gate = self.enterContext(patch.object(mac.release, "before_stop", return_value=False))
        host = mac.Supervisor(app, None)
        stage(host.previous, "1.0.0")
        sentinel = self.temp / "work"
        sentinel.write_text("identity")
        host.install("1.0.2", "1.0.2", "lease")
        self.assertEqual([read(app), read(host.previous)], ["1.0.1", "1.0.0"])
        gate.return_value = True
        trust.side_effect = [None, ValueError("Untrusted candidate")]
        with self.assertRaisesRegex(ValueError, "Untrusted candidate"):
            host.install("1.0.2", "1.0.2", "lease")
        self.assertTrue(trust.call_args.kwargs["incoming"])
        trust.side_effect = [ValueError("Untrusted installation")]
        with self.assertRaisesRegex(ValueError, "Untrusted installation"):
            host.install("1.0.2", "1.0.2", "lease")
        trust.side_effect = None
        with patch.object(host, "start", side_effect=[RuntimeError("bad health"), None]):
            with self.assertRaises(RuntimeError):
                host.install("1.0.2", "1.0.2", "lease")
        self.assertEqual([read(app), read(host.previous)], ["1.0.1", "1.0.0"])
        with patch.object(host, "start", side_effect=lambda *, upgraded: self.assertEqual((read(app), upgraded), ("1.0.2", True))):
            host.install("1.0.2", "1.0.2", "lease")
        self.assertEqual([read(app), read(host.previous)], ["1.0.2", "1.0.1"])
        self.assertEqual(host.current, "1.0.2")
        self.assertEqual(sentinel.read_text(), "identity")
        self.assertEqual(list(self.temp.glob(".labtender-*")), [])

    @unittest.skipUnless(
        sys.platform == "darwin" and os.getenv("LABTENDER_TEST_MAC_APP"),
        "Set LABTENDER_TEST_MAC_APP to a local Mac build",
    )
    def test_extracted_offline_node(self):
        base = self.temp / "temporary Applications"
        app = mac.unpack(Path(os.environ["LABTENDER_TEST_MAC_APP"]), base)
        version = mac.bundle_version(app)
        self.assertTrue(mac.signing_team(app))
        env = dict(
            HOME=str(self.temp),
            PATH="/usr/bin:/bin",
            LABTENDER_DEMO="1",
            LABTENDER_ADMIN_PORT="19541",
            LABTENDER_PORT="19540",
        )
        with (self.temp / "log").open("a") as log:
            import select
            import socket

            child = subprocess.Popen(
                [app / mac.PYTHON, "-I", "-B", app / mac.ENTRY, "supervise"],
                cwd=self.temp,
                env=env,
                stdout=subprocess.PIPE,
                stderr=log,
            )
            try:
                self.assertTrue(select.select([child.stdout], [], [], 35)[0])
                self.assertEqual(child.stdout.readline().decode().strip(), "ready " + version)
                self.assertTrue((self.temp / "Library/Application Support/Labtender/node.lock").is_file())
                mac.ready(child, version, 19540)
                opener = build_opener(ProxyHandler({}))
                with opener.open("http://127.0.0.1:19540/", timeout=4) as r:
                    self.assertIn(b'id="app"', r.read())
                with opener.open("http://127.0.0.1:19540/api/v1/overview", timeout=4) as r:
                    self.assertTrue(json.load(r)["devices"])
            finally:
                mac.stop(child)
                child.stdout.close()
        self.assertEqual(child.returncode, 0)
        for port in (19540, 19541):
            with socket.socket() as candidate:
                self.assertNotEqual(candidate.connect_ex(("127.0.0.1", port)), 0)
        # Production bootstrap with actual embedded dependencies, no network
        # listeners, broadcasts, Login Items or the user's Application Support.
        probe = """import asyncio, json, os, sys
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path.cwd()))
import httpx, serve, release_update, software_update, nodes, admin
from app import app, home, config, room, identity, demo
assert not demo and home == Path.home() / 'Library/Application Support/Labtender'
assert config['local_only'] and config['devices']==[]
identity.update(nodes.initialize(home / 'node.json', admin.persist))
with patch.object(serve, 'socket'), patch.object(serve.uvicorn, 'Server'):
    serve.main()
manifest = json.loads(Path("RELEASE.json").read_bytes())
expected = None if manifest["localTest"] else manifest["platform"]
assert app.state.updates.platform == expected
if expected:
    assert release_update.key_path().is_file()
    assert not app.state.updates.data["auto"]
assert release_update.key_path().parent == home
async def check():
    access = httpx.ASGITransport(app=app.state.management, client=('127.0.0.1',51001))
    base='http://127.0.0.1:8081'
    async with httpx.AsyncClient(transport=access, base_url=base, trust_env=False,
                                headers={'origin':base, 'x-labtender':'manage'}) as browser:
        status=(await browser.get('/manage/software')).json()
        assert status["supported"] == bool(expected)
        assert status["current"] == manifest["version"]
        r=await browser.get('/manage/plugins')
        assert {x['capability'] for x in r.json()}=={'slice','bed-train','bed-infer','filament-analysis'}
        assert [x['capability'] for x in r.json() if x.get('localOnly')]==['filament-analysis']
        assert not any(x['enabled'] for x in r.json())
        assert (await browser.post('/manage/plugins',json={'id':'bed-trainer','action':'enable'})).status_code==200
        resources=(await browser.get('/manage/compute')).json()['workers']
        assert sorted(x['capability'] for x in resources)==['bed-train','filament-analysis'], [x['capability'] for x in resources]
        assert (await browser.get('/manage/bed-ai')).json()['cameras']==[]
        assert (await browser.post('/manage/plugins',json={'id':'bed-inspector','action':'enable'})).status_code==200
        assert (await browser.get('/manage/bed-ai')).json()['enabled']
    await room.plugins.close()
asyncio.run(check())
assert (home/'node.json').is_file() and (home/'config.json').is_file()
assert nodes.initialize(home/'node.json',admin.persist)['nodeId']==identity['nodeId']
"""
        (self.temp / "Library/Application Support/Labtender").mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [app / mac.PYTHON, "-I", "-B", "-c", probe],
            check=True,
            timeout=35,
            cwd=(app / mac.ENTRY).parent,
            env={"HOME": str(self.temp), "PATH": "/usr/bin:/bin"},
        )
        with zipfile.ZipFile(os.environ["LABTENDER_TEST_MAC_APP"]) as z:
            self.assertFalse(
                any(
                    p.lower().endswith(
                        (
                            ".certsigningrequest",
                            ".p12",
                            ".csr",
                            ".pfx",
                            ".key",
                            "developerid_application.cer",
                            "/config.json",
                        )
                    )
                    for p in z.namelist()
                )
            )
        old = base / "old"
        old.mkdir()
        mac.swap(old, app)
        self.assertEqual(mac.bundle_version(old), version)
        mac.swap(old, app)
        self.assertEqual(mac.bundle_version(app), version)
