"""Build a self-contained macOS app from a relocatable CPython 3.13 and locked wheels."""

import argparse
import base64
import hashlib
import json
import re
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from deploy.macos import mac_node  # noqa: E402
from deploy.package import payload  # noqa: E402
from deploy.windows.build import CERTS, fetch  # noqa: E402
from release_update import asset_name  # noqa: E402


def runtime(out):
    if sys.version_info[:2] != (3, 13) or sys.platform != "darwin":
        raise ValueError("Use the macOS relocatable CPython 3.13 distribution")
    exe = Path(sys._base_executable).resolve()
    deps = subprocess.check_output(["/usr/bin/otool", "-L", exe], text=True)
    if any(not s.strip().startswith(("/usr/lib/", "/System/Library/")) for s in deps.splitlines()[1:]):
        raise ValueError("Python executable is not self-contained")
    (out / "bin").mkdir(parents=True)
    shutil.copy(exe, out / "bin/python3.13")
    lib = out / "lib/python3.13"
    shutil.copytree(
        Path(sys.base_prefix) / "lib/python3.13",
        lib,
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "site-packages",
            "*.pyc",
            "test",
            "tests",
            "idlelib",
            "turtledemo",
            "ensurepip",
            "venv",
            "config-3.13-*",
            "_tkinter*",
            "tkinter",
            "lib2to3",
        ),
    )
    for spec in (HERE / "dependencies.lock").read_text().splitlines():
        name, version = spec.split("==")
        dist = metadata.distribution(name)
        if dist.version != version or not dist.files:
            raise ValueError(f"Reinstall pinned dependency: {spec}")
        for file in dist.files:
            if (
                ".." in file.parts
                or file.is_absolute()
                or "__pycache__" in file.parts
                or file.name in {"REQUESTED", "INSTALLER", "direct_url.json", "RECORD"}
                or file.suffix in {".pyc", ".pth"}
            ):
                continue
            src = Path(file.locate())
            digest = base64.urlsafe_b64encode(hashlib.sha256(src.read_bytes()).digest()).decode().rstrip("=")
            if (
                not file.hash
                or file.hash.mode != "sha256"
                or file.hash.value != digest
                or src.resolve() != src
            ):
                raise ValueError(f"Unverified wheel file {file}")
            dest = lib / "site-packages" / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dest)
    for f in out.rglob("*"):
        if f.is_symlink():
            raise ValueError("Unexpected link in runtime")


MACHO = {bytes.fromhex(s) for s in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
)}


def native_files(app):
    for path in sorted((app / "Contents").rglob("*")):
        if path.is_symlink():
            raise ValueError("Links are not supported in the Mac update format")
        if path.is_file():
            with path.open("rb") as stream:
                if stream.read(4) in MACHO:
                    yield path


def identity(requested):
    if requested == "-":
        return requested
    found = subprocess.check_output(
        ["/usr/bin/security", "find-identity", "-p", "codesigning", "-v"], text=True
    )
    pattern = r'([A-Fa-f0-9]{40}) "(Developer ID Application: [^"]+ \(' + mac_node.TEAM + r'\))"'
    matches = [cert for cert, name in re.findall(pattern, found) if requested.upper() == cert.upper() or requested == name]
    if len(matches) != 1:
        raise ValueError("Specify one valid Ekily Developer ID Application identity")
    return matches[0]


def sign(path, signing):
    cmd = ["/usr/bin/codesign", "--force", "--sign", signing]
    if signing != "-":
        cmd += ["--options", "runtime", "--timestamp"]
    for attempt in range(3):
        proc = subprocess.run([*cmd, path], capture_output=True, text=True, timeout=180)
        if proc.returncode == 0:
            return
        if attempt == 2 or "timestamp" not in proc.stderr.lower():
            raise RuntimeError(f"Could not sign {path.name}: {proc.stderr.strip()}")
        time.sleep(2 ** attempt)


def check_native(app):
    binaries = list(native_files(app))
    if not {app / mac_node.PYTHON, app / mac_node.BINARY}.issubset(binaries):
        raise ValueError("Missing native host binary")
    for path in binaries:
        target = app if path == app / mac_node.BINARY else path
        subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", "--all-architectures",
             "-R=" + mac_node.DEVELOPER_ID, target], check=True, timeout=60,
        )
        details = subprocess.run(
            ["/usr/bin/codesign", "-dvv", target], capture_output=True, text=True, check=True, timeout=30,
        ).stderr
        if (not re.search(r"^CodeDirectory .*flags=0x[\da-fA-F]+\([^)]*\bruntime\b", details, re.M)
                or not re.search(r"^Timestamp=\S", details, re.M)
                or f"TeamIdentifier={mac_node.TEAM}" not in details.splitlines()):
            raise ValueError(f"Missing secure timestamp, runtime or team on {path.name}")
    print(f"Verified {len(binaries)} signed Mach-O files", flush=True)


def pack(app, output):
    """Only regular files, including Contents/CodeResources after stapling."""
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_symlink():
                raise ValueError("Unexpected link in Mac app")
            if path.is_file():
                archive.write(path, path.relative_to(app.parent))


def build(output, cache, offline, signing):
    signing = identity(signing)
    cache.mkdir(exist_ok=True, parents=True)
    fetch(cache / "bbl-root.ca", CERTS, offline)
    version = json.loads((ROOT / "package.json").read_bytes())["version"]
    data = payload(ROOT)
    if f'version="{version}"'.encode() not in data["app.py"]:
        raise ValueError("Version mismatch")
    subprocess.run(["swift", "build", "-c", "release"], cwd=HERE, check=True)
    bin_path = Path(
        subprocess.check_output(
            ["swift", "build", "-c", "release", "--show-bin-path"], cwd=HERE, text=True
        ).strip()
    )
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix="build-") as work:
        app = Path(work) / "Labtender.app"
        resources = app / "Contents/Resources"
        host = resources / "host"
        (app / "Contents/MacOS").mkdir(parents=True)
        shutil.copy(bin_path / "Labtender", app / mac_node.BINARY)
        runtime(resources / "runtime")
        for name, content in data.items():
            dest = host / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        shutil.copyfile(cache / "bbl-root.ca", host / "printer.cer")
        shutil.copyfile(HERE / "mac_node.py", app / mac_node.ENTRY)
        (host / "RELEASE.json").write_text(
            json.dumps({"version": version, "localTest": signing == "-", "platform": mac_node.TARGET})
        )
        (app / "Contents/Info.plist").write_bytes(
            plistlib.dumps(
                dict(
                    CFBundleIdentifier=mac_node.IDENTITY,
                    CFBundleName="Labtender",
                    CFBundleExecutable="Labtender",
                    CFBundleShortVersionString=version,
                    CFBundleVersion=version,
                    CFBundlePackageType="APPL",
                    LSMinimumSystemVersion="13.0",
                    LSUIElement=True,
                    NSHighResolutionCapable=True,
                    NSLocalNetworkUsageDescription="与配对的工作室主机和局域网设备通信。",
                    NSBonjourServices=["_ipp._tcp"],
                )
            )
        )
        # The signed app uses -B and cannot populate its own bytecode cache.
        subprocess.run([app / mac_node.PYTHON, "-I", "-B", HERE / "precompile.py",
                        app / mac_node.ENTRY], check=True)
        # Sign every native extension and runtime library before sealing Resources.
        binaries = [f for f in native_files(app) if f != app / mac_node.BINARY]
        for index, path in enumerate(binaries, 1):
            sign(path, signing)
            if index % 10 == 0:
                print(f"Signed {index} of {len(binaries)} nested binaries", flush=True)
        sign(app, signing)
        if signing != "-":
            mac_node.verify_release(app, version)
            check_native(app)
        print(mac_node.signing_team(app), flush=True)
        subprocess.run([app / mac_node.PYTHON, "-I", "-B", app / mac_node.ENTRY, "preflight"], check=True)
        name = asset_name(version, mac_node.TARGET)
        pack(app, Path(work) / name)
        (Path(work) / name).replace(output / name)
        print(output / name)
        print(hashlib.sha256((output / name).read_bytes()).hexdigest())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=ROOT / "artifacts/macos")
    p.add_argument("--cache", type=Path, default=ROOT / "artifacts/macos-cache")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--sign", default="-", help="Developer ID Application identity, default local ad hoc")
    args = p.parse_args()
    build(args.output.resolve(), args.cache, args.offline, args.sign)
