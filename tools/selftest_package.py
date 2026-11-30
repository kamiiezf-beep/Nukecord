"""The installer carries source, not the caches of whoever ran the tests.

    python tools/selftest_package.py

electron-builder copies `extraResources` wholesale, so a `__pycache__` left by a
local suite run rides into the installer: stale bytecode compiled by whatever
Python happened to touch the tree, with absolute paths baked in, and a few
hundred kilobytes of it. This asserts every source directory is filtered.

It also checks that every `from` path exists, because a typo there is a silent
empty folder in the shipped app rather than a build failure.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "web" / "electron" / "package.json"
ELECTRON = PACKAGE.parent

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    if not ok:
        FAILED += 1
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{' - ' + detail if detail and not ok else ''}")


def excludes_caches(entry: dict) -> bool:
    patterns = [p for p in (entry.get("filter") or []) if p.startswith("!")]
    blocked = "".join(patterns)
    return "__pycache__" in blocked and "*.pyc" in blocked


def main() -> int:
    build = json.loads(PACKAGE.read_text(encoding="utf-8"))["build"]
    resources = build.get("extraResources") or []

    print("=== every packaged source path exists ===")
    # The vendored interpreter is built into place, not tracked, so a clean
    # checkout legitimately lacks it. Everything else is source in the repo.
    vendored = {"runtime"}
    for entry in resources:
        if not isinstance(entry, dict):
            continue
        source_name = str(entry.get("from") or "")
        if source_name in vendored:
            print(f"  skip  {source_name} is vendored")
            continue
        source = ELECTRON / source_name
        check(f"{source_name} resolves", source.exists(), str(source))
        check(f"{source_name} has a destination", bool(entry.get("to")), str(entry))

    print("=== no Python caches ride into the installer ===")
    for entry in resources:
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("from") or "")
        if not source.endswith(("runtime", "tools", "functions", "server", "ui")):
            continue
        check(f"{source} filters __pycache__ and *.pyc", excludes_caches(entry),
              json.dumps(entry.get("filter") or []))

    print("=== the packaged runtime is the bundled one ===")
    runtime = ELECTRON / "runtime"
    # The runtime is a vendored artefact, not tracked: a clean checkout does not
    # have it, so a CI run cannot assert its shape. The filters above are the
    # part that must hold everywhere.
    if not runtime.is_dir():
        print("  skip  runtime is not checked out (vendored build artefact)")
    else:
        check("runtime exists", True, str(runtime))
        check("runtime has an interpreter",
              any((runtime / name).exists() for name in ("python.exe", "python")),
              str(list(runtime.glob("python*"))[:3]))
        check("runtime installs its dependencies",
              (runtime / "Lib" / "site-packages").is_dir(), str(runtime / "Lib" / "site-packages"))

    print()
    print(f"{'pass' if not FAILED else 'fail'}: {FAILED} failure(s)")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
