"""Run every selftest in tools/ and report one line each.

    python tools/selftest_all.py

Exit code is the number of files that failed, so this drops into any script.
Each suite is run in its own process because several of them spawn dry runs and
mutate module-level state.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
TIMEOUT_S = 600


def suites() -> list[Path]:
    found = {p for p in TOOLS.glob("selftest_*.py")} | {p for p in TOOLS.glob("*_selftest.py")}
    return sorted(p for p in found if p.name != Path(__file__).name)


def tail(text: str) -> str:
    for line in reversed(text.strip().splitlines()):
        if line.strip():
            return line.strip()
    return ""


def main() -> int:
    files = suites()
    if not files:
        print("no selftests found")
        return 1

    # Discord returns glyphs outside cp1252 (avatars, guild names, the odd
    # replacement char). Inheriting the console's code page turns a passed test
    # into a UnicodeEncodeError mid-print, so pin every child to utf-8.
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    failed = 0
    for path in files:
        started = time.monotonic()
        try:
            run = subprocess.run(
                [sys.executable, str(path)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            code = run.returncode
            output = (run.stdout or "") + (run.stderr or "")
        except subprocess.TimeoutExpired:
            code = 124
            output = f"timed out after {TIMEOUT_S}s"
        elapsed = int((time.monotonic() - started) * 1000)

        if code != 0:
            failed += 1
        print(f"{'ok  ' if code == 0 else 'FAIL'}  {path.name:<24} {elapsed:>6}ms  exit {code}  {tail(output)}")
        if code != 0:
            print(output)

    print()
    print(f"{len(files) - failed}/{len(files)} suites passed")
    return failed


if __name__ == "__main__":
    sys.exit(main())
