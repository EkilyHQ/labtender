"""Build an installable source ZIP with the repository's local plugin catalog."""

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

MODULES = ("__init__", "__main__", "client", "connection", "files", "bridge", "stdio")

# Only these non-Python files may enter the package. In particular, no local
# dashboard address, device data, credentials, test workspaces or plugin cache.
CATALOG = (
    ".agents/plugins/marketplace.json",
    "plugins/labtender/plugin.json",
    "plugins/labtender/.codex-plugin/plugin.json",
    "plugins/labtender/mcp.json",
    "plugins/labtender/.mcp.json",
    "plugins/labtender/assets/mark.svg",
    "plugins/labtender/launch.sh",
    "plugins/labtender/launch.py",
    "plugins/labtender/skills/setup/SKILL.md",
    "plugins/labtender/skills/deploy/SKILL.md",
    "plugins/labtender/skills/deploy/scripts/fetch.py",
    "plugins/labtender/README.md",
    "plugins/labtender/pyproject.toml",
    *(f"plugins/labtender/labtender_mcp/{name}.py" for name in MODULES),
    "plugins/labtender/skills/labtender/SKILL.md",
)


ROOT = Path(__file__).resolve().parent


def build(target: Path):
    root = ROOT.parent / "plugins" / "labtender"
    target.parent.mkdir(exist_ok=True, parents=True)
    files = [root / "README.md", ROOT.parent / "LICENSE"]
    files.extend(root / "labtender_mcp" / (name + ".py") for name in MODULES)
    if any(f.is_symlink() or not f.is_file() for f in files):
        raise ValueError("Source files must be ordinary files")
    payload = {
        f.name if f.name == "LICENSE" else f.relative_to(root).as_posix(): f.read_bytes() for f in files
    }
    # setuptools places the same catalog under the new venv's share directory.
    # A downloaded install doesn't need access to the source repository.
    data = {}
    for name in CATALOG:
        f = ROOT.parent / name
        if not f.is_file() or f.is_symlink():
            raise ValueError(name)
        source = "catalog/" + name
        payload[source] = f.read_bytes()
        dest = "share/labtender/" + Path(name).parent.as_posix()
        data.setdefault(dest, []).append(source)
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    project += "\n[tool.setuptools.data-files]\n"
    for dest, sources in data.items():
        project += f"{json.dumps(dest)} = {json.dumps(sources)}\n"
    payload["pyproject.toml"] = project.encode()
    with ZipFile(target, "w") as archive:
        for name, contents in sorted(payload.items()):
            archive.writestr(ZipInfo("labtender-mcp/" + name), contents, ZIP_DEFLATED)


if __name__ == "__main__":
    build(ROOT.parent / "dist" / "assets" / "labtender-mcp.zip")
