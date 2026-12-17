"""Trusted release client and installer handoff. Stdlib only, also used by the
isolated Windows update service. Never take a URL, command or path from the UI.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
REPO = "EkilyHQ/labtender"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
SHA = re.compile("[0-9a-f]{64}")
WORKER = "/manage/software/worker"
MIB = 1024 * 1024
# Only opaque IDs cross the privileged worker boundary. Never trust a URL
# supplied by a dashboard, a peer, a mirror, or a release note.
DOWNLOAD_SOURCES = {
    "github": "",
    "auto": "",
    "ghfast": "https://ghfast.top/",
    "ghproxy": "https://gh-proxy.com/",
}
KEY = "update.key"


def version(text):
    if not isinstance(text, str) or not VERSION.fullmatch(text):
        raise ValueError("Invalid stable version")
    return tuple(map(int, text.split(".")))


def asset_name(target, platform):
    version(target)
    if platform == "windows":
        return f"Labtender-{target}-windows-x64-setup.exe"
    if platform in ("macos-arm64", "macos-x86_64"):
        return f"Labtender-{target}-{platform}.zip"
    if platform == "linux":
        return f"labtender-{target}.tar.gz"
    raise ValueError("Unsupported platform")


def asset_url(target, platform):
    return f"https://github.com/{REPO}/releases/download/v{target}/{asset_name(target, platform)}"


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if req.full_url == LATEST or parts.scheme != "https" or parts.netloc not in (
            "release-assets.githubusercontent.com", "objects.githubusercontent.com",
        ):
            raise ValueError("Unexpected redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    client = build_opener(ProxyHandler({}), GitHubRedirect())
    return client.open(Request(url, headers={"User-Agent": "Labtender-Updater"}), timeout=30)


def latest(current, platform):
    with fetch(LATEST) as response:
        if response.status != 200:
            raise ValueError("Release lookup failed")
        raw = response.read(MIB + 1)
    if len(raw) > MIB:
        raise ValueError("Release response too large")
    release = json.loads(raw)
    tag = release["tag_name"]
    if (release.get("draft") is not False or release.get("prerelease") is not False
            or not isinstance(tag, str) or not tag.startswith("v")):
        raise ValueError("Expected a published stable release")
    target = tag[1:]
    if version(target) <= version(current):
        return None
    name = asset_name(target, platform)
    asset, = [row for row in release["assets"] if row["name"] == name]
    digest = asset["digest"]
    size = asset["size"]
    if (asset["browser_download_url"] != asset_url(target, platform)
            or asset["state"] != "uploaded" or type(size) is not int
            or not 0 < size <= (256 if platform != "linux" else 64) * MIB
            or not isinstance(digest, str) or not re.fullmatch("sha256:[a-f0-9]{64}", digest)):
        raise ValueError("Unverified release asset")
    notes = (release.get("body") or "").strip()[:8000]
    return dict(version=target, digest=digest[7:], size=size, notes=notes)


def download(release, platform, dest, stopped=lambda: False, *, source="github"):
    if source not in DOWNLOAD_SOURCES:
        raise ValueError("Unknown download source")
    url = asset_url(release["version"], platform)
    for mirror in (("ghfast", "ghproxy") if source == "auto" else (() if source == "github" else (source,))):
        # The mirror knows only the public binary URL. Discard any partial or
        # mismatched response before making a fresh request to GitHub.
        with tempfile.TemporaryDirectory(dir=dest.parent) as work:
            tmp = Path(work) / "verified"
            try:
                _receive(release, DOWNLOAD_SOURCES[mirror] + url, tmp, stopped)
            except (OSError, ValueError, http.client.HTTPException):
                if stopped():
                    raise InterruptedError() from None
            else:
                with tmp.open("rb") as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
                return
    _receive(release, url, dest, stopped)


def _receive(release, url, dest, stopped):
    if stopped():
        raise InterruptedError()
    expected = release["size"]
    digest = hashlib.sha256()
    end = time.monotonic() + 900
    with fetch(url) as response, dest.open("xb") as out:
        if response.status != 200:
            raise ValueError("Download failed")
        while True:
            if stopped() or time.monotonic() > end:
                raise TimeoutError("Download cancelled")
            data = response.read(min(MIB, expected + 1))
            if not data:
                break
            expected -= len(data)
            if expected < 0:
                raise ValueError("Asset too large")
            digest.update(data)
            out.write(data)
        if expected or digest.hexdigest() != release["digest"]:
            raise ValueError("Asset digest mismatch")


def unpack(archive, folder, target):
    """Decode the bounded, files-only USTAR format emitted by deploy/package.py."""
    prefix = "labtender-" + target
    remaining = 256 * MIB
    with tarfile.open(archive, "r:gz") as package:
        for index, member in enumerate(package):
            path = PurePosixPath(member.name)
            remaining -= member.size
            if (index >= 4096 or remaining < 0 or not member.isfile() or member.size < 0
                    or len(path.parts) < 2 or path.parts[0] != prefix or ".." in path.parts
                    or "\\" in member.name or str(path) != member.name):
                raise ValueError("Unexpected release entry")
            dest = folder / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with package.extractfile(member) as source, dest.open("xb") as stream:
                shutil.copyfileobj(source, stream)
    root = folder / prefix
    manifest = json.loads((root / "RELEASE.json").read_bytes())
    if (manifest["version"] != target or manifest["files"]["deploy/host.py"]
            != hashlib.sha256((root / "deploy/host.py").read_bytes()).hexdigest()):
        raise ValueError("Installer identity mismatch")
    return root


def key_path():
    if os.name == "nt":
        return ROOT.parent / "network" / KEY
    if sys.platform == "darwin" and (ROOT / "mac_node.py").is_file():
        return Path.home() / "Library/Application Support/Labtender" / KEY
    return Path.home() / ".config/labtender" / KEY


def exchange(action, **fields):
    """Only the private management listener accepts worker calls."""
    key = json.loads(key_path().read_bytes())
    conn = http.client.HTTPConnection("127.0.0.1", 8081, timeout=8)
    try:
        conn.request("POST", WORKER, json.dumps(dict(action=action, **fields)), {
            "Origin": "http://127.0.0.1:8081", "X-Labtender": "manage",
            "Content-Type": "application/json", "X-Labtender-Worker": key,
        })
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Update worker unavailable")
        return json.loads(response.read(2048))
    finally:
        conn.close()


def before_stop(target, lease):
    version(target)
    return exchange("switch", target=target, lease=lease).get("ready") is True


def perform(platform, current, work, install, stopped=lambda: False):
    claim = exchange("claim")
    if not claim:
        return
    lease = claim["lease"]
    if not SHA.fullmatch(lease):
        raise ValueError("Invalid operation")
    try:
        # Independently re-resolve the official release. Never elevate a file
        # written by LocalService, or trust even its cached checksum.
        asset = latest(current, platform)
        if not asset or (asset["version"], asset["digest"]) != (claim["target"], claim["digest"]):
            raise ValueError("Publication changed")
        with tempfile.TemporaryDirectory(dir=work, prefix="package-") as temp:
            base = Path(temp)
            package = base / asset_name(asset["version"], platform)
            download(asset, platform, package, stopped, source=claim.get("source", "github"))
            if stopped():
                raise InterruptedError()
            install(package, asset["version"], lease)
    except Exception:
        # A busy preflight already released its lease. A restarted dashboard
        # recognizes rollback by comparing the on-disk attempt to its version.
        exchange("failed", lease=lease)
        raise


def install_linux(package, target, lease):
    root = unpack(package, package.parent, target)
    subprocess.run([sys._base_executable, "-I", "-B", str(root / "deploy/host.py"),
                    "upgrade", "--scheduled", lease], cwd=root, check=True, timeout=2400)


if __name__ == "__main__":
    if sys.platform != "linux" or os.geteuid() == 0:
        raise SystemExit(1)
    os.umask(0o077)
    current = json.loads((ROOT / "RELEASE.json").read_bytes())["version"]
    perform("linux", current, ROOT.parents[1], install_linux)
