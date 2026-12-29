"""Build the same small Pi bundle from a clean build on CI or a release host."""
import argparse
import gzip
import hashlib
import io
import json
import re
import tarfile
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
# Keep a positive list. A running checkout may contain private data and test media.
MODULES = """
admin app bed_check bed_ai bed_model branding camera device_support device_adapters device_templates diagnostics studio_queue_view studio_discovery studio_migration studio_council studio_recovery studio_checkpoint studio_events studio_outcomes studio_resume
discovery lan_discovery template_catalog template_sources file_cache view_cache shared_files studio_folders file_folders storage_info studio_dataset studio_data filament_catalog hms_catalog ipp_client jobs json_device materials new_jobs nodes mesh mesh_feed mesh_h2 mesh_http mesh_overlay windows_host
path_cache photo photo_print print_history printers protocols recovery reprint serve
slice_info slice_stats studio_report stream telemetry release_update software_update
host_plugins compute compute_policy compute_profile compute_center filament_analysis history_match feed_tracker extrusion_index supply_records supply_backup library_backup bambu_slicer model_mesh shared_devices lan_mesh studio_mesh studio_telemetry studio_chat resident resident_council telegram_bridge telegram_cards studio_members studio_store studio_plans studio_consensus studio_center studio_devices studio_content studio_tasks studio_catalog studio_directory studio_usage studio_compute studio_workloads peer_details replica_data replica_recover replica_store replication
""".split()
MCP = "__init__ api gateway jobs schemas service uploads".split()
TEMPLATES = "bambu-a1 bambu-x2d princiao-smart-2-pro".split()
FILES = [
    "LICENSE", "THIRD_PARTY_NOTICES.txt", "requirements.txt", "deploy/linux.lock", "deploy/labtender.service", "deploy/host.py",
    "deploy/verify.py", "deploy/prepare_resume.py", "deploy/migrate_photos.py", "deploy/mark_roll_sources.py", "deploy/README.md", "deploy/macos/README.md", "deploy/RECOVERY.md", "deploy/HOST-PLUGINS.md", "dist/index.html", "dist/manage.html",
    "dist/mark.svg", "dist/sample-cover.svg", "dist/sample-top.svg",
    "deploy/STUDIO.md", "deploy/RESIDENT.md",
    "dist/assets/labtender-mcp.zip", "templates/registry/current.json",
    *(name + ".py" for name in MODULES),
    *("agent_mcp/" + name + ".py" for name in MCP),
    *("templates/" + name + ".json" for name in TEMPLATES),
]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def payload(root):
    paths = list(FILES)
    for f in (root / "dist/assets").iterdir():
        if re.fullmatch(r"(?:index|manage|style|Admin|DashboardSettings|stepViewer|step\.worker|occt-import-js|toolpath\.worker)-[\w-]{8}\.(?:css|js|wasm)", f.name):
            paths.append("dist/assets/" + f.name)
    files = {}
    for name in paths:
        path = root / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Missing or linked file: {name}")
        files[name] = path.read_bytes()
    for page in ("index", "manage"):
        assets = re.findall(r'(?:src|href)="/(assets/[^"]+)"', files[f"dist/{page}.html"].decode())
        if not assets or any("dist/" + path not in files for path in assets):
            raise ValueError(f"Incomplete {page} assets")
    # Lazy imports only appear in the compiled module graph, not index.html.
    # Validate references without widening the release file allowlist.
    for name, body in files.items():
        if name.startswith("dist/assets/") and name.endswith(".js"):
            for ref in re.findall(rb"""["'](?:\./|/?assets/)([\w.-]+-[\w-]{8}\.(?:css|js|wasm))["']""", body):
                if "dist/assets/" + ref.decode() not in files:
                    raise ValueError(f"Missing asset referenced by {name}: {ref.decode()}")
    if not any(name.startswith("dist/assets/toolpath.worker-") for name in files):
        raise ValueError("Missing toolpath worker")
    return files


def build(root, dest, commit):
    version = json.loads((root / "package.json").read_bytes())["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Expected a stable package version and full Git commit")
    files = payload(root)
    lock = json.loads((root / "package-lock.json").read_bytes())
    if (version != lock["version"] or version != lock["packages"][""]["version"]
            or f'version="{version}"'.encode() not in files["app.py"]):
        raise ValueError("Dashboard versions disagree")
    plugin = json.loads((root / "plugins/labtender/plugin.json").read_bytes())["version"]
    bridge = files["dist/assets/labtender-mcp.zip"]
    with ZipFile(io.BytesIO(bridge)) as z:
        for path in ("plugin.json", ".codex-plugin/plugin.json", "skills/deploy/SKILL.md",
                     "skills/deploy/scripts/fetch.py"):
            relative = "plugins/labtender/" + path
            if z.read("labtender-mcp/catalog/" + relative) != (root / relative).read_bytes():
                raise ValueError("Stale plugin catalog, rebuild first")
    files["RELEASE.json"] = json.dumps(dict(
        version=version, commit=commit, plugin=plugin,
        files={name: sha(data) for name, data in files.items()},
    ), sort_keys=True, indent=2).encode() + b"\n"
    dest.mkdir(parents=True, exist_ok=True)
    prefix = "labtender-" + version
    archive = dest / (prefix + ".tar.gz")
    with archive.open("wb") as stream, gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.USTAR_FORMAT) as tar:
            for name, data in sorted(files.items()):
                member = tarfile.TarInfo(prefix + "/" + name)
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
    client = dest / f"labtender-mcp-{plugin}.zip"
    client.write_bytes(bridge)
    checksums = "".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in (archive, client))
    (dest / "SHA256SUMS").write_text(checksums)
    return checksums


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/release")
    args = parser.parse_args()
    print(build(ROOT, args.output, args.commit), end="")
