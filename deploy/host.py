"""Install, upgrade or roll back one Labtender user service on Linux."""
import argparse
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOME = Path.home()
SOURCE = Path(__file__).resolve().parents[1]
BASE = HOME / ".local/share/labtender"
RELEASES = BASE / "releases"
DATA = HOME / ".config/labtender"
UNIT = HOME / ".config/systemd/user/labtender.service"
PRIOR = BASE / "previous-version"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
PRIVATE = [ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def manifest(root):
    release = json.loads((root / "RELEASE.json").read_bytes())
    if not VERSION.fullmatch(release["version"]) or not re.fullmatch("[0-9a-f]{40}", release["commit"]):
        raise ValueError("Invalid release identity")
    required = {"serve.py", "app.py", "requirements.txt", "deploy/host.py", "deploy/verify.py",
                "deploy/labtender.service", "dist/index.html", "dist/assets/labtender-mcp.zip"}
    if not required.issubset(release["files"]):
        raise ValueError("Incomplete release")
    for name, digest in release["files"].items():
        path = root / name
        if (not path.is_relative_to(root) or Path(name).is_absolute() or path.resolve() != path
                or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError(f"Release file failed validation: {name}")
    return release


def system(*args, capture=False):
    return subprocess.run(["systemctl", "--user", *args], check=True, timeout=60,
                          text=True, stdout=subprocess.PIPE if capture else None).stdout


def unit_bytes(version):
    # The old documented manual installation stays intact, including its venv.
    template = (SOURCE / "deploy/labtender.service").read_text()
    if version == "manual":
        return template.encode()
    if not VERSION.fullmatch(version):
        raise ValueError("Invalid installed version")
    path = "%h/.local/share/labtender"
    return template.replace(path, f"{path}/releases/{version}").encode()


def installed():
    info = system("show", UNIT.name, "-p", "FragmentPath,DropInPaths,LoadState,ActiveState",
                  capture=True)
    state = dict(line.split("=", 1) for line in info.splitlines() if "=" in line)
    if state.get("LoadState") == "not-found" and state.get("ActiveState") == "inactive" and not UNIT.exists() and not UNIT.is_symlink():
        return None
    if (state.get("LoadState") != "loaded" or state.get("FragmentPath") != str(UNIT) or state.get("DropInPaths")
            or UNIT.is_symlink() or not UNIT.is_file()):
        raise ValueError("Custom unit or drop-in detected. Keep the existing deployment intact.")
    content = UNIT.read_bytes()
    if content == unit_bytes("manual"):
        return "manual"
    match = re.search(rb"/releases/([0-9.]+)/venv/", content)
    if match and content == unit_bytes(match[1].decode()):
        return match[1].decode()
    raise ValueError("Unrecognized service. Do not overwrite custom units.")


def initial_config(interface, lan, host, addresses):
    net = ipaddress.IPv4Network(lan)
    if not any(net.subnet_of(n) for n in PRIVATE) or net.prefixlen > 30:
        raise ValueError("Use a trusted private IPv4 subnet")
    if (interface in ("lo", "tailscale0") or not any(
        row["ifname"] == interface and "UP" in row["flags"]
        and any(a.get("family") == "inet" and a["prefixlen"] == net.prefixlen
                and ipaddress.IPv4Address(a["local"]) in net for a in row["addr_info"])
        for row in addresses
    )):
        raise ValueError("Interface and subnet must match an active local IPv4 network")
    if host and not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local", host):
        raise ValueError("Expected a .local hostname")
    return dict(interface=interface, lan=str(net), hosts=[host] if host else [],
                lan_management=False, devices=[])


def atomic(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(content)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def compatible_wheels(python, names, env):
    # Ask the destination interpreter's pip about ABI/platform support, not the build host.
    script = """
import json, sys
from pip._vendor.packaging.tags import sys_tags
from pip._vendor.packaging.utils import parse_wheel_filename
tags = set(sys_tags())
result = []
for name in json.load(sys.stdin):
    try:
        if tags.intersection(parse_wheel_filename(name)[3]):
            result.append(name)
    except ValueError:
        pass
print(json.dumps(result))
"""
    return set(json.loads(subprocess.check_output(
        [python, "-I", "-c", script], input=json.dumps(names), text=True, env=env, timeout=90)))


def collect_wheels(python, folders, pending, staging, env):
    candidates = {}
    for folder in folders:
        if folder.is_symlink() or not folder.is_dir():
            continue
        for wheel in folder.glob("*.whl"):
            fields = wheel.name.split("-")
            if len(fields) not in (5, 6) or wheel.is_symlink() or not wheel.is_file():
                continue
            key = (fields[0].lower(), fields[1])
            if key in pending:
                candidates.setdefault(wheel.name, []).append((wheel, key))
    if not candidates:
        return
    for name in sorted(compatible_wheels(python, list(candidates), env)):
        for wheel, key in candidates[name]:
            if key not in pending:
                break
            try:
                data = wheel.read_bytes()
            except OSError:
                continue
            if "--hash=sha256:" + hashlib.sha256(data).hexdigest() in pending[key].split()[1:]:
                atomic(staging / name, data)
                del pending[key]
                break


def install_dependencies(python, target, wheelhouse):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    env["PIP_CONFIG_FILE"] = os.devnull
    base = [python, "-I", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir"]
    lock = target / "deploy/linux.lock"
    pending = {}
    for line in lock.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"([\w.]+)==([^ ]+)(?: --hash=sha256:[a-f0-9]{64})+", line)
        if not match:
            raise ValueError("Invalid Linux wheel lock")
        pending[(match[1].lower(), match[2])] = line
    root = HOME / ".cache/labtender"
    cache = root / "wheels"
    folders = [cache, *sorted(root.glob("deploy-*/verified"), reverse=True),
               *sorted(root.glob("deploy-*/wheels"), reverse=True)]
    if wheelhouse:
        folders.insert(0, wheelhouse.resolve(strict=True))
    try:
        source = json.loads((DATA / "software-update.json").read_bytes()).get("source")
    except (OSError, ValueError, AttributeError):
        source = "github"
    indexes = ["https://pypi.org/simple"]
    if source in ("auto", "ghfast", "ghproxy"):
        indexes.insert(0, "https://pypi.tuna.tsinghua.edu.cn/simple")
    flags = ["--require-hashes", "--only-binary=:all:"]
    with tempfile.TemporaryDirectory(dir=target) as work:
        staging = Path(work)
        count = len(pending)
        collect_wheels(python, folders, pending, staging, env)
        print(f"Verified local wheels: {count-len(pending)}/{count}", flush=True)
        if pending and wheelhouse:
            raise ValueError("Missing verified offline wheels: " + ", ".join(k[0] for k in pending))
        for index in indexes:
            if not pending:
                break
            with tempfile.TemporaryDirectory(dir=target) as folder:
                required = staging / "missing.txt"
                required.write_text("\n".join(pending.values()) + "\n")
                try:
                    subprocess.run(base + ["download", "--dest", folder, "--index-url", index,
                                           "--retries", "1", "--timeout", "12", "--no-deps",
                                           *flags, "-r", required], env=env, check=True, timeout=600)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    if index == indexes[-1]:
                        raise
                    print("Dependency mirror unavailable or invalid, retrying PyPI")
                collect_wheels(python, [Path(folder)], pending, staging, env)
        if pending:
            raise ValueError("Missing verified wheels: " + ", ".join(k[0] for k in pending))
        subprocess.run(base + ["install", "--no-index", "--find-links", staging,
                               *flags, "-r", lock, "-r", target / "requirements.txt"], env=env, check=True)
        try:
            cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            if cache.is_symlink():
                raise OSError("Unsafe wheel cache")
            for wheel in staging.glob("*.whl"):
                dest = cache / wheel.name
                data = wheel.read_bytes()
                if dest.is_symlink() or not dest.is_file() or dest.read_bytes() != data:
                    atomic(dest, data)
        except OSError as exc:
            print("Wheel cache update skipped:", exc, file=sys.stderr)


def prepare(release, wheelhouse):
    target = RELEASES / release["version"]
    if target.exists():
        if (target.is_symlink() or manifest(target) != release
                or not (target / "venv/bin/python").is_file()):
            raise ValueError("Different build already stored under that version")
        return
    # A venv embeds absolute paths. Build it at its final location, off the live path.
    target.mkdir(mode=0o700)
    try:
        for name in [*release["files"], "RELEASE.json"]:
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / name, path)
        manifest(target)
        (target / "hms").symlink_to(BASE / "hms", target_is_directory=True)
        env = target / "venv"
        python = env / "bin/python"
        subprocess.run([sys.executable, "-I", "-m", "venv", env], check=True)
        install_dependencies(python, target, wheelhouse)
        subprocess.run([python, "-I", "-m", "pip", "check"], check=True)
        # No live data, MQTT, IPP or UDP during preflight.
        with tempfile.TemporaryDirectory() as scratch:
            # Let the target interpreter prepare its ordinary import cache
            # while the previous version is still serving requests.
            subprocess.run([python, "-s", "-c", "import serve; assert serve.demo"],
                           cwd=target, env={"HOME": scratch, "LABTENDER_DEMO": "1"}, check=True)
    except BaseException:
        shutil.rmtree(target)
        raise


class ProbeTimeout(ValueError):
    """Only the separate read-only verifier is eligible for a cold-start retry."""


def ready(version):
    import http.client
    for _ in range(120):
        conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=1)
        try:
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            data = json.loads(response.read(4096))
            if response.status == 200 and data.get("status") == "ok" and (
                version == "manual" or data.get("version") == version
            ):
                break
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.5)
    else:
        raise ValueError("Local dashboard not ready")
    system("is-active", "--quiet", UNIT.name)
    if version != "manual":
        root = RELEASES / version
        try:
            subprocess.run([root / "venv/bin/python", "-I", root / "deploy/verify.py", version],
                           check=True, timeout=30)
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 75:
                raise
            raise ProbeTimeout("Dashboard verifier timed out") from exc
        except subprocess.TimeoutExpired as exc:
            raise ProbeTimeout("Dashboard verifier exceeded its process deadline") from exc


def start_verified(version):
    system("start", UNIT.name)
    try:
        ready(version)
    except ProbeTimeout:
        # On slower SD cards the UI and MCP service may still be warming
        # after /healthz is green. Don't restart or replay the installation.
        print("Cold-start verification timed out. Rechecking in 60 seconds.", file=sys.stderr)
        time.sleep(60)
        ready(version)


def snapshot():
    # Called only while the old process is stopped. Never restore stale queues automatically.
    folder = BASE / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    dest = Path(tempfile.mkdtemp(dir=folder, prefix=time.strftime("%Y%m%d-%H%M%S-")))
    shutil.copytree(DATA, dest / "data", symlinks=True)
    shutil.copyfile(UNIT, dest / UNIT.name)
    print("Private backup:", dest)
    return dest


def prune_upgrade(active, previous, saved):
    """Run under .deploy.lock, outside the activation/rollback transaction."""
    backups = BASE / "backups"
    if (not shutil.rmtree.avoids_symlink_attacks or installed() != active
            or PRIOR.read_text().strip() != previous
            or RELEASES.resolve() != RELEASES or backups.resolve() != backups
            or saved.parent != backups or saved.is_symlink()
            or not (saved / "data/config.json").is_file()
            or (saved / UNIT.name).read_bytes() != unit_bytes(previous)):
        raise ValueError("Cannot verify retained deployment")
    if previous != "manual":
        prior = RELEASES / previous
        if (prior.is_symlink() or not (prior / "venv/bin/python").is_file()
                or manifest(prior)["version"] != previous):
            raise ValueError("Rollback version not intact")

    for parent in (RELEASES, backups):
        for path in parent.iterdir():
            if path.is_symlink() or not path.is_dir() or path.is_mount():
                continue
            try:
                if parent == RELEASES:
                    if path.name in (active, previous) or not VERSION.fullmatch(path.name):
                        continue
                    marker = path / "RELEASE.json"
                    if (marker.is_symlink() or not marker.is_file()
                            or json.loads(marker.read_bytes())["version"] != path.name
                            or not (path / "deploy/host.py").is_file()):
                        continue
                elif (path == saved or not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-z0-9_]{8}", path.name)
                      or {child.name for child in path.iterdir()} != {"data", UNIT.name}
                      or (path / "data").is_symlink() or not (path / "data").is_dir()
                      or (path / UNIT.name).is_symlink() or not (path / UNIT.name).is_file()):
                    continue
                shutil.rmtree(path)
                print("Removed old deployment:", path.name)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print("Cleanup skipped:", path.name, exc, file=sys.stderr)


def allow_switch(target, lease):
    # The verified bundle runs under python -I, outside of the service venv.
    spec = importlib.util.spec_from_file_location("release_update", SOURCE / "release_update.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    if not helper.before_stop(target, lease):
        raise ValueError("Deferred or cancelled while preparing; existing service left running")


def switch(old, new, *, rollback=False, scheduled=None):
    if old:
        size = sum(p.stat().st_size for p in DATA.rglob("*") if not p.is_symlink() and p.is_file())
        if shutil.disk_usage(BASE).free < size + 16 * 1024**2:
            raise ValueError("Not enough space for private backup")
        if not rollback:
            ready(old)
        if scheduled:
            allow_switch(new, scheduled)
        system("stop", UNIT.name)
        try:
            saved = snapshot()
        except BaseException:
            # No unit changes yet. Even a full disk must not prevent restart.
            system("start", UNIT.name)
            raise
    try:
        atomic(UNIT, unit_bytes(new))
        system("daemon-reload")
        start_verified(new)
        if old:
            atomic(PRIOR, old.encode())
        else:
            system("enable", UNIT.name)
    except BaseException:
        print("Activation failed, restoring the previous service", file=sys.stderr)
        system("stop", UNIT.name)
        if old:
            atomic(UNIT, unit_bytes(old))
        else:
            system("disable", UNIT.name)
            UNIT.unlink(missing_ok=True)
        system("daemon-reload")
        if old:
            start_verified(old)
        raise
    return saved if old else None


def check_host():
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ValueError("Run as the Linux service user, not root")
    if sys.version_info < (3, 11):
        raise ValueError("Python 3.11+ required, 3.13 recommended")
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        if os.environ.get(key) and Path(os.environ[key]) != HOME / (
                ".config" if key == "XDG_CONFIG_HOME" else ".local/share"):
            raise ValueError("Custom XDG paths require manual deployment")
    current = installed()
    print("Installed:", current or "none", "Python:", sys.version.split()[0],
          "Config:", (DATA / "config.json").is_file(), "Bambu CA:", (DATA / "printer.cer").is_file())
    missing = [tool for tool in ("ffmpeg", "ipptool", "ippfind", "avahi-resolve") if not shutil.which(tool)]
    if missing:
        print("Optional tools missing:", ", ".join(missing))
    return current


def deploy(args, release):
    current = check_host()
    if args.action == "check":
        print("Package verified:", release["version"], release["commit"])
        if not shutil.which("ip") or not all(importlib.util.find_spec(k) for k in ("venv", "ensurepip")):
            raise ValueError("Install iproute2 and the matching python3-venv package")
        return
    if args.action == "status":
        if not current:
            raise ValueError("Service not installed")
        ready(current)
        return
    version = release["version"]
    config = None
    pending = BASE / ".install-pending"
    if args.action == "install":
        if current or (BASE / "serve.py").exists() or DATA.is_symlink():
            raise ValueError("Existing service or private data found. Check status before upgrading.")
        addresses = json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show"]))
        config = initial_config(args.interface, args.lan, args.host, addresses)
        resume = DATA.exists()
        if resume:
            # Only resume the exact initial activation that failed, never adopt
            # existing private data or overwrite edited settings through install.
            if (not pending.is_file() or pending.read_text() != version
                    or (DATA / "config.json").is_symlink()
                    or json.loads((DATA / "config.json").read_bytes()) != config):
                raise ValueError("Existing private data found. Do not reinstall over it.")
        for address, port in (("0.0.0.0", 8080), ("127.0.0.1", 8081)):
            with socket.socket() as sock:
                sock.bind((address, port))
    elif not current or not (DATA / "config.json").is_file():
        raise ValueError("No existing installation to upgrade or roll back")
    elif args.action == "rollback":
        version = PRIOR.read_text().strip()
        unit_bytes(version)
        target = BASE if version == "manual" else RELEASES / version
        if not (target / "venv/bin/python").is_file() or not (target / "serve.py").is_file():
            raise ValueError("Previous installation is incomplete")
        if version != "manual" and manifest(target)["version"] != version:
            raise ValueError("Invalid rollback target")
    elif current == "manual":
        if not args.adopt:
            raise ValueError("Use upgrade --adopt only for the documented manual service")
    elif tuple(map(int, version.split("."))) < tuple(map(int, current.split("."))):
        raise ValueError("Use rollback to return to the previous version")
    if current == version:
        ready(current)
        return
    if args.action != "rollback":
        prepare(release, args.wheelhouse)
    if installed() != current:
        raise ValueError("Service changed during preparation")
    if config is not None:
        UNIT.parent.mkdir(parents=True, exist_ok=True)
        if resume:
            if json.loads((DATA / "config.json").read_bytes()) != config:
                raise ValueError("Private configuration changed while preparing")
        else:
            DATA.mkdir(mode=0o700, parents=True)
            atomic(DATA / "config.json", json.dumps(config, indent=2).encode())
            atomic(pending, version.encode())
    saved = switch(current, version, rollback=args.action == "rollback", scheduled=getattr(args, "scheduled", None))
    pending.unlink(missing_ok=True)
    print("Active:", version)
    if args.action == "upgrade" and saved:
        try:
            prune_upgrade(version, current, saved)
        except Exception as exc:
            # The new service is already healthy. Never roll it back for cleanup.
            print("Upgrade succeeded, cleanup incomplete:", exc, file=sys.stderr)


def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "install", "upgrade", "rollback", "status"):
        sub = actions.add_parser(action)
        if action == "install":
            sub.add_argument("--interface", required=True)
            sub.add_argument("--lan", required=True)
            sub.add_argument("--host")
        if action == "upgrade":
            sub.add_argument("--adopt", action="store_true")
            sub.add_argument("--scheduled", help=argparse.SUPPRESS)
        if action in ("install", "upgrade"):
            sub.add_argument("--wheelhouse", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    release = manifest(SOURCE)
    if args.action in ("check", "status"):
        return deploy(args, release)
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ValueError("Run as the Linux service user")
    RELEASES.mkdir(parents=True, exist_ok=True)
    with (BASE / ".deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy(args, release)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Deployment failed: {error}")
