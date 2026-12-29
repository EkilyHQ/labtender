"""Build-time only. Compile the shipped startup path before sealing Resources."""
from pathlib import Path
import py_compile
import runpy
import sys


def compile_imports(root, modules):
    sources = set()
    for module in modules:
        if not (name := getattr(module, "__file__", None)):
            continue
        source = Path(name).resolve()
        if source.is_relative_to(root) and source.suffix == ".py":
            sources.add(source)
    for source in sorted(sources):
        # The ZIP does not preserve mtimes. Keep the source, verify it on
        # import, and keep the builder's absolute paths out of tracebacks.
        py_compile.compile(str(source), dfile="Labtender/" + str(source.relative_to(root)),
                           doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
    return len(sources)


if __name__ == "__main__":
    entry = Path(sys.argv[1]).resolve()
    root = entry.parent.parent
    if (entry != root / "host/mac_node.py" or not sys.flags.isolated or
            not sys.dont_write_bytecode or Path(sys.executable).resolve() != root / "runtime/bin/python3.13"):
        raise SystemExit("Run only with the isolated bundle interpreter during packaging")
    sys.argv = [str(entry), "preflight"]
    runpy.run_path(str(entry), run_name="__main__")
    print("Compiled startup modules:", compile_imports(root, list(sys.modules.values())), flush=True)
