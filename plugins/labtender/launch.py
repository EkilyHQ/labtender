"""Isolated launch. Import this plugin, never modules in the host worktree."""

import sys
from pathlib import Path


def launch():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from labtender_mcp.server import Service
    from labtender_mcp.stdio import run

    run(Service(plugin=True))


if __name__ == "__main__":
    launch()
