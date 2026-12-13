"""Download a verified stable Labtender host release without executing it."""
import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

REPO = "EkilyHQ/labtender"
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
MAX_SIZE = 64 * 1024 * 1024


def read(url, limit):
    request = Request(url, headers={"User-Agent": "Labtender-deploy"})
    with urlopen(request, timeout=45) as response:
        if not response.url.startswith("https://"):
            raise ValueError("Expected HTTPS")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Oversized response")
        return data


def fetch(version, directory):
    if version != "latest" and not TAG.fullmatch(version):
        raise ValueError("Expected latest or vMAJOR.MINOR.PATCH")
    endpoint = "latest" if version == "latest" else "tags/" + version
    release = json.loads(read(f"https://api.github.com/repos/{REPO}/releases/{endpoint}", 1024**2))
    tag = release["tag_name"]
    if (release["draft"] or release["prerelease"] or not TAG.fullmatch(tag)
            or version not in ("latest", tag)):
        raise ValueError("Not the requested stable release")
    name = f"labtender-{tag[1:]}.tar.gz"
    asset, = (item for item in release["assets"] if item["name"] == name)
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    if (asset["browser_download_url"] != url or asset["state"] != "uploaded"
            or not 0 < asset["size"] <= MAX_SIZE):
        raise ValueError("Unexpected release asset")
    data = read(url, asset["size"])
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != asset["size"] or asset.get("digest") != "sha256:" + digest:
        raise ValueError("Missing or mismatched GitHub release digest")
    directory.mkdir(parents=True, exist_ok=True)
    # Exclusive creation, including on retries and competing downloads.
    with tempfile.NamedTemporaryFile(dir=directory) as tmp:
        tmp.write(data)
        tmp.flush()
        os.link(tmp.name, directory / name)
    return {"tag": tag, "version": tag[1:], "file": str(directory / name), "sha256": digest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", nargs="?", default="latest")
    parser.add_argument("--output", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        print(json.dumps(fetch(args.version, args.output)))
    except (ValueError, OSError, TypeError, KeyError) as error:
        parser.exit(1, f"Release download failed: {error}\n")
