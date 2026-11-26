"""
sn_bench.py — launch Super Nuke across the whole fleet and total the pings.

The Super Nuke tab spawns one child per bot with ``BOT_INDEX``/``BOT_COUNT`` so
each bot claims its own channel slice; this tool does exactly the same thing
from the command line so the numbers can be measured without the GUI.

    python tools/sn_bench.py --seconds 30 --channels 250
    python tools/sn_bench.py --seconds 20 --channels 120 --guild 157458...

A bounded run (``--seconds`` > 0) drains and exits, so the totals are real:
every message carries ``@everyone``/``@here``, which is what Discord's own
channel ping counter shows.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import deploy  # noqa: E402

SUMMARY = re.compile(r"flood done: (\{.*\})")


def main() -> int:
    ap = argparse.ArgumentParser(description="measure super nuke fleet throughput")
    ap.add_argument("--config", default=None)
    ap.add_argument("--guild", default="", help="guild id; empty means every guild")
    ap.add_argument("--channels", type=int, default=250)
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--concurrency", type=int, default=24)
    ap.add_argument("--flood-concurrency", type=int, default=64)
    ap.add_argument("--message", default="@everyone @here bench ping {n}")
    ap.add_argument("--rps", type=int, default=48)
    args = ap.parse_args()

    cfg = deploy.read_config(args.config)
    bots = deploy.bot_roster(cfg)
    if not bots:
        print("no bots in config")
        return 1

    script = ROOT / "functions" / "super_nuke.py"
    if not script.is_file():
        print(f"missing {script}")
        return 1

    started = time.perf_counter()
    children: list[tuple[str, subprocess.Popen]] = []
    for index, bot in enumerate(bots):
        env = os.environ.copy()
        env["BOT_TOKEN"] = bot["token"]
        env["BOT_INDEX"] = str(index)
        env["BOT_COUNT"] = str(len(bots))
        env["BOT_MESSAGES"] = args.message.replace("{n}", str(index + 1))
        env["SN_CHANNELS"] = str(args.channels)
        env["SN_SECONDS"] = str(args.seconds)
        env["SN_CONCURRENCY"] = str(args.concurrency)
        env["SN_FLOOD_CONCURRENCY"] = str(args.flood_concurrency)
        env["NUKE_RPS"] = str(args.rps)
        env["PYTHONIOENCODING"] = "utf-8"
        env["CONFIG_PATH"] = str(Path(args.config).resolve()) if args.config else ""
        child = subprocess.Popen(
            [sys.executable, "-u", str(script)],
            cwd=str(script.parent),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env=env,
        )
        children.append((bot["name"], child))
        print(f"launched {bot['name']} pid={child.pid}", flush=True)

    totals = {"pings": 0, "messages": 0, "channels": 0}
    for name, child in children:
        for line in child.stdout:
            line = line.rstrip()
            if "[SN-" not in line:
                continue
            if "flood done:" in line or "pings ·" in line or "clear" in line:
                print(f"  [{name}] {line.split('] ', 1)[-1]}", flush=True)
            match = SUMMARY.search(line)
            if match:
                import ast

                try:
                    data = ast.literal_eval(match.group(1))
                except (ValueError, SyntaxError):
                    continue
                totals["pings"] += int(data.get("pings", 0))
                totals["messages"] += int(data.get("messages", 0))
                totals["channels"] = max(totals["channels"], int(data.get("channels", 0)))
        child.wait()
    spent = time.perf_counter() - started
    print("", flush=True)
    print(f"pings   : {totals['pings']:,} @everyone/@here", flush=True)
    print(f"messages: {totals['messages']:,}", flush=True)
    print(f"wall    : {spent:.1f}s  ·  {totals['pings'] / spent:.1f} ping/s aggregate", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
