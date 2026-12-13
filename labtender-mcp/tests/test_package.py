"""The plugin delivered by the dashboard must match the repository catalog."""

import json
import runpy
import tempfile
import tomllib
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


class PackageTests(unittest.TestCase):
    def test_installable_catalog_matches_repository(self):
        build = runpy.run_path(str(ROOT / "package.py"))["build"]
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "labtender-mcp.zip"
        build(out)
        first = out.read_bytes()
        build(out)
        self.assertEqual(out.read_bytes(), first)
        with ZipFile(out) as z:
            prefix = "labtender-mcp/"

            def read(path):
                return z.read(prefix + path)

            pyproject = tomllib.loads(read("pyproject.toml").decode())
            self.assertEqual(
                pyproject["project"]["scripts"]["labtender-mcp"], "labtender_mcp.__main__:main"
            )
            paths = pyproject["tool"]["setuptools"]["data-files"]
            files = set()
            for dest, names in paths.items():
                for name in names:
                    self.assertTrue(name.startswith("catalog/"))
                    relative = name.removeprefix("catalog/")
                    self.assertEqual(dest, "share/labtender/" + Path(relative).parent.as_posix())
                    self.assertEqual(read(name), (ROOT.parent / relative).read_bytes())
                    files.add(name)
            allowed = files | {"README.md", "LICENSE", "pyproject.toml"}
            allowed.update(
                "labtender_mcp/" + name + ".py"
                for name in (
                    "__init__",
                    "__main__",
                    "client",
                    "connection",
                    "files",
                    "bridge",
                    "stdio",
                )
            )
            self.assertCountEqual(z.namelist(), [prefix + name for name in allowed])
            catalog = json.loads(read("catalog/.agents/plugins/marketplace.json"))
            plugin = next(p for p in catalog["plugins"] if p["name"] == "labtender")
            self.assertEqual(plugin["source"], {"source": "local", "path": "./plugins/labtender"})
            base = "catalog/plugins/labtender/"
            portable = json.loads(read(base + "plugin.json"))
            codex = json.loads(read(base + ".codex-plugin/plugin.json"))
            self.assertEqual(portable["name"], plugin["name"])
            self.assertEqual(codex["name"], portable["name"])
            self.assertEqual(codex["version"], portable["version"])
            self.assertEqual(portable["version"], pyproject["project"]["version"])
            self.assertEqual(codex["interface"], portable["extensions"]["com.openai"]["interface"])
            self.assertIn(base + codex["interface"]["logo"].removeprefix("./"), files)
            self.assertIn(base + codex["onboardingSkill"].removeprefix("./"), files)
            stdio = json.loads(read(base + "mcp.json"))["mcpServers"]
            self.assertEqual(stdio, json.loads(read(base + ".mcp.json"))["mcpServers"])
            self.assertEqual(set(stdio), {"labtender"})
            self.assertEqual(stdio["labtender"]["type"], "stdio")
            # Portable manifests reject absolute executables and bare "." as cwd.
            # A direct stdio launch alone does not exercise Codex's manifest loader.
            self.assertEqual(stdio["labtender"]["command"], "sh")
            self.assertEqual(stdio["labtender"]["cwd"], "./")
            self.assertEqual(stdio["labtender"]["args"], ["./launch.sh"])
            self.assertIn(base + stdio["labtender"]["args"][0].removeprefix("./"), files)
            self.assertIn(b"launch.py", read(base + "launch.sh"))
            self.assertIn(b"Bridge(plugin=True)", read(base + "launch.py"))
            self.assertEqual(
                codex["onboardingSkill"], portable["extensions"]["com.openai"]["onboardingSkill"]
            )
            self.assertIn(b"configure_labtender", read(base + "skills/setup/SKILL.md"))
            self.assertIn(base + "skills/deploy/SKILL.md", files)
            self.assertIn(base + "skills/deploy/scripts/fetch.py", files)
            self.assertEqual(pyproject["project"]["dependencies"], [])
            for module in (name for name in allowed if name.startswith("labtender_mcp/")):
                self.assertEqual(read(module), read(base + module))
                for forbidden in [
                    b"/manage/",
                    b"/api/v1/",
                    b"from PIL",
                    b"import agent_mcp",
                    b"class Jobs",
                ]:
                    self.assertNotIn(forbidden, read(module))
