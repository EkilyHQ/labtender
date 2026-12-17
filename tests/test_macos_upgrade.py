"""Opt-in Mac upgrade rehearsal. No production node, hardware, remote release or login item."""
import asyncio
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from admin import persist
from deploy.macos import mac_node as mac
import release_update as release
import software_update as sw


def ports():
    with socket.socket() as a, socket.socket() as b:
        for s in (a, b):
            s.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


# The demo server intentionally has no update worker. Restore just the platform
# check on the test management port, keeping real networking and hardware off.
BOOT = """
import os, sys
from pathlib import Path
assert os.environ['LABTENDER_DEMO'] == '1'
sys.path.insert(0, str(Path.cwd()))
import serve, software_update
def check(server):
    serve.app.state.updates.platform = software_update.installed_platform(serve.app.version)
serve.main(on_server=check)
"""


@unittest.skipUnless(sys.platform == "darwin" and os.getenv("LABTENDER_TEST_NOTARIZED_MAC_APP")
                     and os.getenv("LABTENDER_TEST_PREVIOUS_MAC_APP"), "Needs local release and older Mac fixture")
class MacUpgrade(unittest.TestCase):
    def test_real_incoming_package_download_test_rollback_and_retry(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = base / "Library/Application Support/Labtender"
        home.mkdir(parents=True)
        marker = home / "node.json"
        marker.write_bytes(b'{"nodeId":"isolated"}')
        previous = Path(os.environ["LABTENDER_TEST_PREVIOUS_MAC_APP"])
        incoming = Path(os.environ["LABTENDER_TEST_NOTARIZED_MAC_APP"])
        old_app = mac.unpack(previous, base / "User Applications")
        old = mac.bundle_version(old_app)
        with zipfile.ZipFile(incoming) as z:
            target = json.loads(z.read("Labtender.app/Contents/Resources/host/RELEASE.json"))["version"]
        self.assertGreater(release.version(target), release.version(old))
        self.assertEqual(incoming.name, release.asset_name(target, mac.TARGET))
        body = incoming.read_bytes()
        asset = dict(name=incoming.name, digest="sha256:" + hashlib.sha256(body).hexdigest(),
                     size=len(body), browser_download_url=release.asset_url(target, mac.TARGET), state="uploaded")
        listing = json.dumps(dict(tag_name="v"+target, draft=False, prerelease=False, assets=[asset])).encode()
        public, private = ports()
        env = dict(HOME=str(base), PATH="/usr/bin:/bin", LABTENDER_DEMO="1",
                   LABTENDER_PORT=str(public), LABTENDER_ADMIN_PORT=str(private))
        self.enterContext(patch.dict(os.environ, env, clear=True))
        log = self.enterContext((base / "node.log").open("a"))
        host = mac.Supervisor(old_app, log)
        self.addCleanup(lambda: mac.stop(host.child))
        verify = mac.verify_release
        connection = http.client.HTTPConnection

        def verify_package(app, version, *, incoming=False):
            # Before the first public Mac release there is no older Developer ID
            # install. Only this test's explicitly supplied source fixture may
            # be ad hoc. Every incoming package must pass the real Apple checks.
            if app == old_app and version == old and not incoming:
                if mac.signing_team(app) == "TeamIdentifier=not set":
                    return
            verify(app, version, incoming=incoming)

        def start(app, logfile):
            return subprocess.Popen([app / mac.PYTHON, "-I", "-B", "-c", BOOT],
                                    cwd=(app / mac.ENTRY).parent, stdout=logfile,
                                    stderr=logfile, stdin=subprocess.DEVNULL)

        def local(address, port, **options):
            self.assertEqual(address, "127.0.0.1")
            return connection(address, private if port == 8081 else port, **options)

        reason = ""
        fetched = []

        def fetch(url):
            self.assertIn(url, (release.LATEST, asset["browser_download_url"]))
            fetched.append(url)
            data = io.BytesIO(listing if url == release.LATEST else body)
            data.status = 200
            return data

        def controller(version):
            return sw.Updates(version, mac.TARGET, home, persist, lambda: reason)

        def idle_update():
            updates.idle_since = time.monotonic() - sw.IDLE_SECONDS - 1
            release.perform(mac.TARGET, old, home, host.install)

        self.enterContext(patch.object(mac, "verify_release", side_effect=verify_package))
        self.enterContext(patch.object(mac, "server", side_effect=start))
        self.enterContext(patch.object(http.client, "HTTPConnection", side_effect=local))
        self.enterContext(patch.object(release, "fetch", side_effect=fetch))
        updates = controller(old)
        self.enterContext(patch.object(release, "exchange",
                                       side_effect=lambda action, **kw: updates.worker(dict(action=action, **kw))))
        host.start()
        pid = host.child.pid
        asyncio.run(updates.check())
        self.assertFalse(updates.data["auto"])
        self.assertIsNone(updates.data["scheduled"])
        asyncio.run(updates.change(dict(action="configure", auto=True)))
        self.assertEqual(updates.data["scheduled"], "auto")
        reason = sw.device_block([dict(kind="3d", online=True, state="RUNNING")])
        idle_update()
        self.assertEqual(fetched, [release.LATEST])
        self.assertIn("工作", updates.hold)
        reason = ""
        before = release.before_stop

        def become_busy(*args):
            updates.transfers += 1
            try:
                return before(*args)
            finally:
                updates.transfers -= 1

        with patch.object(release, "before_stop", side_effect=become_busy):
            idle_update()
        self.assertIn("传输", updates.hold)
        self.assertEqual(host.child.pid, pid)
        self.assertIsNone(host.child.poll())
        self.assertFalse(host.previous.exists())
        self.assertEqual(mac.bundle_version(old_app), old)

        with patch.object(mac, "updater_ready", side_effect=RuntimeError("management unavailable")):
            with self.assertRaisesRegex(RuntimeError, "management unavailable"):
                idle_update()
        self.assertIsNone(host.child.poll())
        self.assertNotEqual(host.child.pid, pid)
        self.assertEqual((host.current, mac.bundle_version(old_app)), (old, old))
        self.assertFalse(host.previous.exists())
        updates = controller(old)
        self.assertTrue(updates.status()["failed"])
        asyncio.run(updates.check())
        self.assertIsNone(updates.data["scheduled"])
        asyncio.run(updates.change(dict(action="install", version=target)))
        idle_update()
        self.assertTrue(mac.updater_ready(target))
        self.assertEqual((host.current, mac.bundle_version(host.previous)), (target, old))
        verify(host.app, target, incoming=True)
        self.assertEqual(fetched.count(asset["browser_download_url"]), 3)
        self.assertFalse(list(home.glob("package-*")))
        self.assertFalse(list(old_app.parent.glob(".labtender-*")))
        self.assertEqual(marker.read_bytes(), b'{"nodeId":"isolated"}')
        updates = controller(target)
        self.assertTrue(updates.data["auto"])
        self.assertIsNone(updates.data["latest"])
