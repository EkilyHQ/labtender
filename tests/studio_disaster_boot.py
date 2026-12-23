"""Stdin supervisor, launched only in isolated mode by studio_disaster.py."""

import select, json, sys, subprocess as sp, os, tempfile, pathlib, base64, zipfile, io, hashlib

if not sys.flags.isolated or not __debug__ or __name__ != "__main__":
    raise RuntimeError("Launch from studio_disaster.py")
os.umask(0o077)
which = sys.argv[1]
assert which in ("a", "b", "c", "d", "e", "f")
folder = None
with tempfile.TemporaryDirectory(prefix="labtender-drill-", dir=folder) as dirname:
    wd = pathlib.Path(dirname).resolve()
    (wd / ".qa").write_text("studio-drill")
    disk, failed = wd / "data", wd / "unplugged"
    disk.mkdir()
    data = base64.b64decode(sys.stdin.buffer.readline())
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            assert not name.startswith("/") and ".." not in name and name.endswith((".py", ".json", ".3mf"))
            path = wd / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(z.read(name))
    print(json.dumps(dict(bundle=hashlib.sha256(data).hexdigest(), tmpfs=bool(folder))), flush=True)

    def start():
        assert disk.is_dir() and not failed.exists()
        return sp.Popen(
            [sys.executable, "-I", "-B", "-u", "drill_worker.py", which],
            cwd=wd,
            env=dict(
                PATH=os.environ.get("PATH", "/usr/bin:/bin"),
                HOME=str(disk),
                TMPDIR=dirname,
                LANG="C.UTF-8",
                XDG_CONFIG_HOME=str(disk / ".config"),
                XDG_CACHE_HOME=str(disk / ".cache"),
            ),
            stdin=sp.PIPE,
        )

    child = None
    try:
        child = start()
        queued = bytearray()
        while True:
            if child is not None and child.poll() is not None:
                raise RuntimeError("Worker stopped")
            if b"\n" not in queued:
                if not select.select([sys.stdin.buffer], [], [], 0.5)[0]:
                    continue
                part = os.read(0, 65536)
                if not part:
                    break
                queued.extend(part)
                continue
            end = queued.index(b"\n") + 1
            raw = bytes(queued[:end])
            del queued[:end]
            if raw == b"STOP\n":
                break
            if raw in (b"CRASH\n", b"RESTART\n"):
                assert child and child.poll() is None
                old = child.pid
                child.kill()
                code = child.wait(timeout=12)
                child.stdin.close()
                assert code == -9
                child = None
                if raw == b"CRASH\n":
                    disk.rename(failed)
                    failed.chmod(0)
                    assert not disk.exists()
                print(json.dumps(dict(killed=old, offline=not disk.exists(), exit=code)), flush=True)
                if raw == b"RESTART\n":
                    child = start()
                continue
            if raw == b"REJOIN\n":
                assert child is None
                failed.chmod(0o700)
                failed.rename(disk)
                child = start()
                continue
            assert raw.startswith(b"{")
            if child:
                child.stdin.write(raw)
                child.stdin.flush()
    finally:
        if child:
            child.stdin.close()
            try:
                child.wait(timeout=7)
            except sp.TimeoutExpired:
                child.kill()
                child.wait()
        if failed.exists():
            failed.chmod(0o700)
print('{"cleaned":true}', flush=True)
