"""Submit a signed ZIP once and export a verified, stapled Mac update ZIP.

Distribution never uses the submission bytes. This tool does not publish releases.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from deploy.macos import build, mac_node  # noqa: E402
from release_update import asset_name  # noqa: E402

XCRUN = "/usr/bin/xcrun"


def sha(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def checksums(path, digest):
    """Preserve the other platforms when exporting into a release directory."""
    sums = path.parent / "SHA256SUMS"
    if sums.is_symlink() or path.with_suffix(".zip.sha256").is_symlink():
        raise ValueError("Unexpected link in checksum destination")
    rows = sums.read_text(encoding="ascii").splitlines() if sums.exists() else []
    line = f"{digest}  {path.name}\n"
    contents = "".join(row + "\n" for row in rows if not row.endswith("  " + path.name)) + line
    for dest, text in ((path.with_suffix(".zip.sha256"), line), (sums, contents)):
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", newline="\n",
                                         dir=path.parent, delete=False) as temp:
            temp.write(text)
        Path(temp.name).replace(dest)


def service(profile, action, *args):
    # The system tool reads the keychain directly. Never accept passwords here.
    cmd = [XCRUN, "notarytool", action, "--keychain-profile", profile, "--output-format", "json", *args]
    result = subprocess.run(cmd, text=True, capture_output=True, timeout=1200)
    if result.returncode:
        # Avoid copying email addresses, URLs with credentials or signed S3 URLs to build logs.
        reason = re.sub(r"https?://\S+|\S+@\S+", "[redacted]", result.stderr.strip())[:420]
        raise RuntimeError(f"Apple notarytool {action} failed ({result.returncode}): {reason}")
    return json.loads(result.stdout)


def receipt(log, submitted, job):
    if (str(UUID(log["jobId"])) != job or log.get("sha256") != submitted
            or log.get("status") != "Accepted" or type(log.get("statusCode")) is not int
            or log["statusCode"] != 0
            or any(row.get("severity") == "error" for row in log.get("issues") or [])):
        raise ValueError("Notary result does not approve this exact submission")


def verify_stapled(app, version):
    subprocess.run([XCRUN, "stapler", "validate", app], timeout=180, check=True)
    mac_node.verify_release(app, version, incoming=True)
    if Path("/usr/bin/syspolicy_check").exists():
        subprocess.run(["/usr/bin/syspolicy_check", "distribution", app], timeout=240, check=True)
    subprocess.run([app / mac_node.PYTHON, "-I", "-B", app / mac_node.ENTRY, "preflight"],
                   timeout=90, check=True)


def finalize(archive, output, job, profile, *, no_acceleration=False, max_wait=1800):
    if not archive.is_file() or archive.is_symlink() or archive.parent.resolve() == output.resolve():
        raise ValueError("Keep the signed submission separate from the stapled update package")
    digest = sha(archive)
    record = archive.with_suffix(".notary.json")
    if record.exists():
        previous = json.loads(record.read_bytes())
        if previous["sha256"] != digest or (job and str(UUID(job)) != previous["id"]):
            raise ValueError("Prior submission has a different identity. Keep both builds separate.")
        job = previous["id"]
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix=".notary-") as tmp:
        work = Path(tmp)
        app = mac_node.unpack(archive, work / "submission")
        version = mac_node.bundle_version(app)
        name = asset_name(version, mac_node.TARGET)
        if archive.name != name:
            raise ValueError("Wrong release file name")
        mac_node.verify_release(app, version)
        build.check_native(app)
        if not job:
            flags = ["--no-s3-acceleration"] if no_acceleration else []
            response = service(profile, "submit", "--no-wait", *flags, archive)
            job = response["id"]
        job = str(UUID(job))
        print("Notarization ID", job, flush=True)
        if not record.exists():
            with record.open("x") as f:
                json.dump(dict(id=job, sha256=digest), f)
                f.flush()
                os.fsync(f.fileno())
        deadline = time.monotonic() + max_wait
        delay = 12
        while True:
            info = service(profile, "info", job)
            if str(UUID(info["id"])) != job:
                raise ValueError("Unexpected submission")
            print("Apple status:", info["status"], flush=True)
            if info["status"] != "In Progress":
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Processing continues. Run the same command to resume without uploading.")
            time.sleep(delay)
            delay = min(delay * 2, 90)
        log = service(profile, "log", job)
        archive.with_suffix(".notary-log.json").write_text(json.dumps(log, indent=2))
        if info["status"] != "Accepted":
            raise ValueError(f"Apple returned {info['status']}. Review the local notary log.")
        receipt(log, digest, job)
        if sha(archive) != digest:
            raise ValueError("Submission changed during notarization")
        print("Apple issues:", len(log.get("issues") or []), flush=True)
        subprocess.run([XCRUN, "stapler", "staple", app], timeout=180, check=True)
        # Verify the bytes delivered to end users and the updater, not just the
        # app in the signing directory. Never sign or change code after stapling.
        final = work / name
        build.pack(app, final)
        check = mac_node.unpack(final, work / "verify")
        verify_stapled(check, version)
        checksum = sha(final)
        if (output / name).exists() and sha(output / name) != checksum:
            raise FileExistsError("The export directory contains another build of this version")
        final.replace(output / name)
        checksums(output / name, checksum)
        print("Verified stapled release", output / name, checksum)
        return output / name


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--profile", required=True, help="Existing notarytool keychain profile")
    parser.add_argument("--output", type=Path, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--submit", action="store_true", help="Submit if there is no receipt")
    action.add_argument("--resume", metavar="SUBMISSION_UUID", help="Use this existing Apple submission")
    parser.add_argument("--no-s3-acceleration", action="store_true")
    args = parser.parse_args()
    finalize(args.archive.absolute(), args.output.absolute(), args.resume, args.profile,
             no_acceleration=args.no_s3_acceleration)
