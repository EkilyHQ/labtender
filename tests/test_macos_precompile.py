"""Verify bundled bytecode without requiring a signing identity."""
from pathlib import Path
import tempfile
import unittest


class BundledImports(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_only_imported_bundle_sources_get_checked_relocatable_bytecode(self):
        import importlib.util
        import marshal
        from types import SimpleNamespace
        from deploy.macos.precompile import compile_imports

        root = self.temp.resolve() / "Resources"
        root.mkdir()
        src = root / "startup.py"
        src.write_text("a = 1\n")
        outside = self.temp / "not_in_bundle.py"
        outside.write_text("pass\n")
        modules = [SimpleNamespace(__file__=str(p)) for p in (src, src, outside)] + [None]
        self.assertEqual(compile_imports(root, modules), 1)
        cache, = self.temp.rglob("*.pyc")
        data = cache.read_bytes()
        self.assertEqual(int.from_bytes(data[4:8], "little"), 3)
        self.assertEqual(data[8:16], importlib.util.source_hash(src.read_bytes()))
        self.assertEqual(marshal.loads(data[16:]).co_filename, "Labtender/startup.py")
