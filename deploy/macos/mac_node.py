"""Per-user Mac launcher. No root helper, arbitrary commands or external Python."""

import ctypes
import http.client
import json
import os
import platform
import plistlib
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent
APP = ROOT.parents[2]
HOME = Path.home() / "Library/Application Support/Labtender"
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

import release_update as release  # noqa: E402

TARGET = "macos-" + platform.machine()
IDENTITY = "com.ekily.labtender"
# Pin the publisher and certificate class, not an expiring certificate fingerprint.
TEAM = "68U6592CW5"
DEVELOPER_ID = (
    "anchor apple generic"
    " and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
    " and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
    f' and certificate leaf[subject.OU] = "{TEAM}"'
)
APP_REQUIREMENT = f'{DEVELOPER_ID} and identifier "{IDENTITY}"'

PYTHON = "Contents/Resources/runtime/bin/python3.13"
ENTRY = "Contents/Resources/host/mac_node.py"
BINARY = "Contents/MacOS/Labtender"


def unpack(package, parent):
    """Extract the exact files-only layout from build.py, never links or aliases."""
    left = 512 * release.MIB
    with zipfile.ZipFile(package) as z:
        for index, row in enumerate(z.infolist()):
            path = PurePosixPath(row.filename)
            mode = row.external_attr >> 16
            left -= row.file_size
            if (
                index >= 20000
                or left < 0
                or not stat.S_ISREG(mode)
                or path.parts[:2] != ("Labtender.app", "Contents")
                or ".." in path.parts
                or str(path) != row.filename
                or "\\" in row.filename
            ):
                raise ValueError("Invalid Mac archive")
            dest = parent / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(row) as inp, dest.open("xb") as out:
                shutil.copyfileobj(inp, out)
            dest.chmod(0o755 if mode & 0o111 else 0o644)
    return parent / "Labtender.app"


def bundle_version(app):
    meta = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    target = meta["CFBundleShortVersionString"]
    release.version(target)
    if (
        meta.get("CFBundleIdentifier") != IDENTITY
        or meta.get("CFBundleExecutable") != "Labtender"
        or meta.get("CFBundleVersion") != target
        or meta.get("CFBundlePackageType") != "APPL"
        or not all((app / p).is_file() for p in (ENTRY, PYTHON, BINARY))
        or json.loads((app / ENTRY).with_name("RELEASE.json").read_bytes())["version"] != target
    ):
        raise ValueError("Mac bundle identity mismatch")
    return target


def signing_team(app):
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True, timeout=90)
    result = subprocess.run(
        ["/usr/bin/codesign", "-dv", app], capture_output=True, text=True, check=True, timeout=15
    )
    return next(line for line in result.stderr.splitlines() if line.startswith("TeamIdentifier="))


def verify_release(app, target, *, incoming=False):
    """Validate the sealed Mac application before invoking any of its code."""
    if app.is_symlink() or bundle_version(app) != target:
        raise ValueError("Mac version mismatch")
    manifest = json.loads((app / ENTRY).with_name("RELEASE.json").read_bytes())
    if manifest.get("localTest") is not False or manifest.get("platform") != TARGET:
        raise ValueError("Not a production build for this Mac")
    # SecRequirement checks the Apple chain, Developer ID class, Team ID and
    # identifier together. An untrusted signature can print a matching team.
    requirement = APP_REQUIREMENT + (" and notarized" if incoming else "")
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--strict", "--deep", "--all-architectures",
         "-R=" + requirement, app],
        check=True, timeout=90,
    )
    if incoming:
        # Built-in macOS checks only. No Xcode or user-controlled PATH needed.
        subprocess.run(
            ["/usr/sbin/spctl", "--assess", "--type", "execute", "--ignore-cache", app],
            check=True, timeout=120,
        )


def swap(a, b):
    # Both paths are in the same user-writable Applications directory. Atomic
    # exchange leaves an intact bundle at the original launch location on power loss.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(a), os.fsencode(b), 0x00000002) != 0:
        raise OSError(ctypes.get_errno(), "Could not swap Mac bundles")


def updater_ready(target):
    conn = http.client.HTTPConnection("127.0.0.1", 8081, timeout=2)
    try:
        conn.request("GET", "/manage/software")
        response = conn.getresponse()
        if response.status != 200:
            return False
        info = json.loads(response.read(128 * 1024))
        return info.get("current") == target and info.get("supported") is True
    finally:
        conn.close()


def ready(child, target, port=8080, timeout=40, *, require_updater=False):
    deadline = time.monotonic() + timeout
    while child.poll() is None and time.monotonic() < deadline:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            data = json.loads(response.read(2048))
            if (
                response.status == 200
                and data["status"] == "ok"
                and data["version"] == target
                and child.poll() is None
            ):
                conn.request("GET", "/")
                page = conn.getresponse()
                if (page.status == 200 and b'id="app"' in page.read(8192)
                        and (not require_updater or updater_ready(target))):
                    return
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError):
            pass
        finally:
            conn.close()
        time.sleep(0.25)
    raise RuntimeError("Dashboard health check failed")


def stop(child):
    if child and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=25)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def server(app, log):
    return subprocess.Popen(
        [app / PYTHON, "-I", "-B", app / ENTRY, "serve"],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        cwd=app.parent,
    )


class Supervisor:
    def __init__(self, app, log):
        self.app, self.log = app, log
        self.previous = app.with_name("." + app.name + ".backup")
        self.stopping = threading.Event()
        self.child = None
        self.current = bundle_version(app)

    def announce(self):
        print("ready", self.current, flush=True)

    def start(self, *, upgraded=False):
        self.child = server(self.app, self.log)
        ready(self.child, self.current, int(os.getenv("LABTENDER_PORT", "8080")), require_updater=upgraded)
        self.announce()

    def install(self, package, target, lease):
        tmp = Path(tempfile.mkdtemp(dir=self.app.parent, prefix=".labtender-"))
        # Keep the only working copy even if the second atomic swap itself fails.
        holds_original = False
        try:
            if release.version(target) <= release.version(self.current):
                raise ValueError("Refusing a non-upgrade")
            verify_release(self.app, self.current)
            staged = unpack(package, tmp)
            verify_release(staged, target, incoming=True)
            subprocess.run(
                [staged / PYTHON, "-I", "-B", staged / ENTRY, "preflight"],
                check=True,
                cwd=tmp,
                timeout=60,
                stdout=self.log,
                stderr=self.log,
            )
            if self.previous.is_symlink():
                raise ValueError("Unrecognized rollback slot")
            if self.previous.exists():
                previous = bundle_version(self.previous)
                if release.version(previous) >= release.version(self.current):
                    raise ValueError("Rollback bundle identity mismatch")
                verify_release(self.previous, previous)
            if self.stopping.is_set() or not release.before_stop(target, lease):
                return
            print("installing", flush=True)
            stop(self.child)
            old = self.current
            try:
                swap(self.app, staged)
                holds_original = True
                self.current = target
                self.start(upgraded=True)
                # Retire the older backup only after the dashboard has started.
                if self.previous.exists():
                    swap(staged, self.previous)
                else:
                    staged.rename(self.previous)
                holds_original = False
            except Exception:
                stop(self.child)
                if holds_original:
                    swap(self.app, staged)
                    holds_original = False
                self.current = old
                self.start()
                raise
        finally:
            if not holds_original:
                shutil.rmtree(tmp, ignore_errors=True)
            elif self.log:
                print("Retained previous application in", tmp, file=self.log, flush=True)

    def run(self):
        parent = os.getppid()
        signal.signal(signal.SIGTERM, lambda *_: self.stopping.set())
        signal.signal(signal.SIGINT, lambda *_: self.stopping.set())
        try:
            self.start()
            # Ad hoc builds have no updater credentials. Do not poll a different
            # service on the default port when running an isolated instance.
            auto_update = (
                os.getenv("LABTENDER_DEMO") != "1"
                and os.getenv("LABTENDER_PORT", "8080") == "8080"
                and os.getenv("LABTENDER_ADMIN_PORT", "8081") == "8081"
                and json.loads((self.app / ENTRY).with_name("RELEASE.json").read_bytes()).get("localTest")
                is False
            )
            next_check = time.monotonic() + 10
            while not self.stopping.wait(1) and os.getppid() == parent:
                if self.child.poll() is not None:
                    raise RuntimeError("Dashboard exited")
                if auto_update and time.monotonic() >= next_check:
                    try:
                        release.perform(TARGET, self.current, HOME, self.install, self.stopping.is_set)
                    except Exception as exc:
                        print("Update failed:", type(exc).__name__, file=self.log, flush=True)
                    next_check = time.monotonic() + 15
        finally:
            stop(self.child)


def main(mode):
    import fcntl

    import certifi

    os.umask(0o077)
    os.chdir(ROOT)
    os.environ["SSL_CERT_FILE"] = certifi.where()
    os.environ["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
    if mode == "preflight":
        os.environ["LABTENDER_DEMO"] = "1"
        import serve

        if serve.app.version != bundle_version(APP) or not (ROOT / "dist/index.html").is_file():
            raise RuntimeError("Mac payload mismatch")
        return
    if mode == "serve":
        import serve

        serve.main()
        return
    if mode != "supervise" or sys.platform != "darwin":
        raise ValueError("Invalid host command")
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (HOME / "node.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        log = HOME / "node.log"
        if log.exists() and log.stat().st_size > 2 * release.MIB:
            log.replace(HOME / "node.log.1")
        with log.open("a", buffering=1) as out:
            Supervisor(APP, out).run()


if __name__ == "__main__":
    main(sys.argv[1])
