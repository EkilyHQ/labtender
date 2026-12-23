"""Build the offline Windows x64 setup on a release host with Python, pip and NSIS 3."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from deploy.package import payload

PYTHON = ("https://www.python.org/ftp/python/3.13.14/python-3.13.14-embed-amd64.zip",
          "90b4e5b9898b72d744650524bff92377c367f44bd5fbd09e3148656c080ad907")
CERTS = ("https://raw.githubusercontent.com/bambulab/BambuStudio/"
         "f75448910c279287556ff8347606c87138c22347/resources/cert/printer.cer",
         "36f2bcee347ec7adce719b5fd350099591a4d3d0ec4e039c7019890d78e152a0")
SOURCES = {
    "ffmpeg-9.1.tar.xz": ("https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz",
                          "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"),
    "zeroconf-0.154.1.tar.gz": ("https://files.pythonhosted.org/packages/66/84/"
        "bfbf32f777495ff9d96aff380570cd1b38e05f8787c0d6d4cc6a144c2033/zeroconf-0.154.1.tar.gz",
        "2fca3578ef75cbb4d623b35679849b7dfbb2ed956910153039354d297e1910b9"),
}
MEDIA = {
    "ffmpeg.exe": "091d16a02e615ee4227182fecb1705a043056a37e768ed7e6426783c31706e26",
    "FFmpeg-COPYING.txt": "246041b6ecf9bc32d718a62c57877c78b5eb397b6467e74ed7ae2626ab189c30",
}
# Only the service runtime and the bindings used by the MCP SDK. No sample
# services, COM servers, post-install scripts, registry tools or Python IDE.
WIN32 = {
    "win32/_win32sysloader.pyd", "win32/servicemanager.pyd", "win32/win32api.pyd",
    "win32/win32event.pyd", "win32/win32service.pyd", "win32/win32job.pyd",
    "win32/win32security.pyd", "win32/lib/pywintypes.py", "win32/lib/win32con.py",
    "win32/lib/win32serviceutil.py", "win32/lib/winerror.py", "win32/license.txt",
    "pywin32_system32/pywintypes313.dll",
}


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(path, item, offline):
    url, digest = item
    if not path.is_file() and not offline:
        with urlopen(url, timeout=90) as response, tempfile.NamedTemporaryFile(
                dir=path.parent, delete=False) as f:
            shutil.copyfileobj(response, f)
        tmp = Path(f.name)
        try:
            if sha(tmp) != digest:
                raise ValueError(f"Unexpected download digest: {url}")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    if not path.is_file() or path.is_symlink() or sha(path) != digest:
        raise ValueError(f"Missing or untrusted dependency: {path}")


def dependencies(cache, offline):
    cache.mkdir(exist_ok=True, parents=True)
    fetch(cache / "python.zip", PYTHON, offline)
    fetch(cache / "bbl-root.ca", CERTS, offline)
    for name, source in SOURCES.items():
        fetch(cache / name, source, offline)
    if not offline and not (cache / "ffmpeg.exe").exists():
        subprocess.run(["bash", str(HERE / "build-media.sh"), str(cache)], check=True)
    for name, digest in MEDIA.items():
        path = cache / name
        if not path.is_file() or path.is_symlink() or sha(path) != digest:
            raise ValueError(f"Missing or untrusted {name}. Rebuild with build-media.sh and Zig 0.14.1")
    wheelhouse = cache / "wheels"
    if not offline:
        subprocess.run([sys.executable, "-m", "pip", "download", "--dest", str(wheelhouse),
                        "--platform", "win_amd64", "--python-version", "3.13",
                        "--implementation", "cp", "--abi", "cp313", "--only-binary=:all:",
                        "--no-deps", "--require-hashes", "-r", str(HERE / "wheels.lock")], check=True)
    found = {sha(p): p for p in wheelhouse.glob("*.whl") if not p.is_symlink()}
    locked = {}
    for line in (HERE / "wheels.lock").read_text().splitlines():
        if line.startswith("#"):
            continue
        package, digest = line.split(" --hash=sha256:")
        if digest not in found or package in locked:
            raise ValueError(f"Missing pinned wheel: {package}")
        locked[package] = found[digest]
    for req in (ROOT / "requirements.txt").read_text().splitlines():
        if req.strip() and req.lower().replace("_", "-") not in locked:
            raise ValueError(f"Windows wheel lock is stale: {req}")
    return locked


def stage(target, cache, wheels, version):
    with ZipFile(cache / "python.zip") as z:
        z.extractall(target)
    # Python isolated mode ignores PATH, the current directory, PYTHONPATH and
    # user site packages. These are all fixed paths below the signed-in admin's
    # protected Program Files directory.
    (target / "python313._pth").write_text("python313.zip\n.\npackages\n", encoding="ascii")
    packages = target / "packages"
    for key, wheel in wheels.items():
        with ZipFile(wheel) as z:
            if key.startswith("pywin32=="):
                for path in sorted(WIN32):
                    (target / Path(path).name).write_bytes(z.read(path))
            else:
                # The locked wheels install at the root. Fail on future wheel
                # layouts which would require pip scheme relocation.
                if any(".data/" in p for p in z.namelist()):
                    raise ValueError(f"Review wheel layout: {key}")
                z.extractall(packages)
    for path, content in payload(ROOT).items():
        if path.startswith("deploy/"):
            continue
        dest = target / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    for name in ("service.py", "tailnet.py", "updater.py", "bootstrap.py", "mark.ico", "wheels.lock", "README.md"):
        shutil.copyfile(HERE / name, target / name)
    for name in ("RECOVERY.md", "HOST-PLUGINS.md", "STUDIO.md", "RESIDENT.md"):
        shutil.copyfile(HERE.parent / name, target / name)
    for name in MEDIA:
        shutil.copyfile(cache / name, target / name)
    shutil.copyfile(cache / "bbl-root.ca", target / "printer.cer")
    (target / "VERSION").write_text(version, encoding="ascii")


def build(cache, out, compiler, offline):
    version = json.loads((ROOT / "package.json").read_bytes())["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or f'version="{version}"' not in (ROOT / "app.py").read_text():
        raise ValueError("Invalid or inconsistent release version")
    locked = dependencies(cache, offline)
    out.mkdir(parents=True, exist_ok=True)
    name = f"Labtender-{version}-windows-x64-setup.exe"
    with tempfile.TemporaryDirectory(prefix="labtender-setup-") as temp:
        tmp = Path(temp)
        stage(tmp / "image", cache, locked, version)
        tray = tmp / "LabtenderTray.exe"
        subprocess.run(["zig", "cc", "-target", "x86_64-windows-gnu", "-Os", "-s", "-Wl,--subsystem,windows",
                        str(HERE / "tray.c"), "-o", str(tray), "-lshell32", "-luser32", "-ladvapi32"], check=True)
        opt = "/" if os.name == "nt" else "-"
        subprocess.run([compiler, opt + "V2", opt + "DVERSION=" + version,
                        opt + "DTRAYFILE=" + str(tray), opt + "DIMAGE=" + str(tmp / "image"), opt + "DOUTPUT=" + str(tmp / name),
                        str(HERE / "installer.nsi")], cwd=HERE, check=True)
        shutil.copyfile(tmp / name, out / name)
    sources = out / f"Labtender-{version}-windows-sources.zip"
    with ZipFile(sources, "w") as z:
        for path in [*(cache / filename for filename in SOURCES),
                     HERE / "build-media.sh", HERE / "tray.c", HERE / "README.md", cache / "FFmpeg-COPYING.txt"]:
            z.writestr(ZipInfo(path.name), path.read_bytes(), compress_type=ZIP_DEFLATED)
    sums = out / "SHA256SUMS"
    existing = sums.read_text().splitlines() if sums.exists() else []
    files = [out / name, sources]
    lines = [s for s in existing if not any(s.endswith("  " + path.name) for path in files)]
    for path in files:
        lines.append(f"{sha(path)}  {path.name}")
        print(lines[-1])
    sums.write_text("".join(s + "\n" for s in lines), encoding="ascii", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "artifacts/windows-deps")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/release")
    parser.add_argument("--makensis", default="makensis")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    build(args.cache.resolve(), args.output.resolve(), args.makensis, args.offline)
