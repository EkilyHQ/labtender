"""Build or check the public, data-only catalog from reviewed template files."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from template_catalog import REGISTRY, validate  # noqa: E402
from template_sources import MAX_BYTES, unique_keys  # noqa: E402


def build(revision):
    root = ROOT / "templates"
    templates = {
        path.stem: json.loads(path.read_bytes(), object_pairs_hook=unique_keys)
        for path in [*sorted(root.glob("*.json")), *sorted((root / "updates").glob("*.json"))]
    }
    result = (
        json.dumps(
            validate(dict(revision=revision, templates=templates)),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    if len(result.encode()) > MAX_BYTES:
        raise ValueError("Template registry too large")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", type=int, help="Write the next reviewed revision")
    args = parser.parse_args()
    if args.revision:
        if REGISTRY.is_file() and json.loads(REGISTRY.read_bytes())["revision"] >= args.revision:
            parser.error("Revision must increase")
        REGISTRY.parent.mkdir(exist_ok=True)
        REGISTRY.write_text(build(args.revision), encoding="utf-8")
    else:
        current = REGISTRY.read_text(encoding="utf-8")
        if build(json.loads(current)["revision"]) != current:
            parser.error("Regenerate the catalog with --revision N")
