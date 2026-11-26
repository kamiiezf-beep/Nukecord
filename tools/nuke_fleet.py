"""
nuke_fleet.py — run the omega pipeline across the fleet, one process per bot,
pinned to the guilds the caller selected.

    python tools/nuke_fleet.py                       # every guild every bot is in
    python tools/nuke_fleet.py --guilds 123,456      # only these guilds
    python tools/nuke_fleet.py --bots b1,b3          # only these bots
    python tools/nuke_fleet.py --dry-run             # print the plan

The pipeline itself is untouched: `functions/omega.py` already handles a whole
guild end to end. This is the fan-out — each bot gets its own interpreter so one
gateway death cannot take the run down with it, and every child's stdout is
relayed with a `[bot]` prefix so a single log pane can carry all of them.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from deploy import bot_roster, read_config  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OMEGA = ROOT / "functions" / "omega.py"

PINGS = re.compile(r"'pings':\s*(\d+)")
RATE = re.compile(r"'msg_per_s':\s*([\d.]+)")
STATS: dict[str, dict] = {}
LOCK = threading.Lock()


def _relay(name: str, proc: subprocess.Popen) -> None:
    for line in iter(proc.stdout.readline, ""):
        if not line:
            break
        if line.strip():
            print(f"[{name}] {line.rstrip()}", flush=True)
        found = PINGS.search(line)
        rate = RATE.search(line)
        if found or rate:
            with LOCK:
                entry = STATS.setdefault(name, {"pings": 0, "rate": 0.0})
                if found:
                    entry["pings"] = max(entry["pings"], int(found.group(1)))
                if rate:
                    entry["rate"] = max(entry["rate"], float(rate.group(1)))
    proc.stdout.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="fleet-wide omega run")
    ap.add_argument("--guilds", default="", help="comma separated guild ids; empty = all")
    ap.add_argument("--bots", default="", help="comma separated roster keys, e.g. b1,b3")
    ap.add_argument("--config", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = read_config(args.config)
    roster = bot_roster(cfg)
    if not roster:
        print("no bots configured", flush=True)
        return 2

    wanted = {part.strip() for part in args.bots.split(",") if part.strip()}
    if wanted:
        roster = [bot for bot in roster if bot["key"] in wanted]
    if not roster:
        print("no matching bots", flush=True)
        return 2

    guilds = ",".join(part.strip() for part in args.guilds.split(",") if part.strip())
    target = f"{len(guilds.split(','))} guild(s)" if guilds else "all guilds"

    print(f"fleet nuke — {len(roster)} bot(s) · {target}", flush=True)
    for bot in roster:
        print(f"  {bot['key']:<3} {bot['name']}", flush=True)

    if args.dry_run:
        return 0

    if not OMEGA.is_file():
        print(f"missing {OMEGA}", flush=True)
        return 2

    children: list[tuple[str, subprocess.Popen]] = []
    for index, bot in enumerate(roster):
        env = os.environ.copy()
        env["BOT_TOKEN"] = bot["token"]
        env["NUKE_TOKEN"] = bot["token"]
        env["GUILD_IDS"] = guilds
        # Owned phases (purge/create/webhook/thread) are sharded by this pair so
        # five processes never build the same 250 channels five times over.
        env["BOT_INDEX"] = str(index)
        env["BOT_COUNT"] = str(len(roster))
        env["ACTIVE_FUNCTIONS_DIR"] = str(OMEGA.parent)
        env["PYTHONIOENCODING"] = "utf-8"
        # 48 of the 50 req/s global, leaving headroom for gateway traffic that
        # shares the same token. Override with NUKE_RPS in the parent env.
        env.setdefault("NUKE_RPS", "48")
        # A fleet run is a batch: every child drains and exits, so the caller
        # that waits on the process (the Deploy tab) actually gets its exit code.
        env["OMEGA_ONESHOT"] = "1"
        if args.config:
            env["CONFIG_PATH"] = str(Path(args.config).resolve())
        else:
            env["CONFIG_PATH"] = str(ROOT / "NukeBotConfig" / "config.json")
        proc = subprocess.Popen(
            [sys.executable, "-u", str(OMEGA)],
            cwd=str(OMEGA.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        children.append((bot["name"], proc))
        print(f"  launched {bot['name']} pid={proc.pid}", flush=True)

    for name, proc in children:
        threading.Thread(target=_relay, args=(name, proc), daemon=True).start()

    failed = 0
    for name, proc in children:
        code = proc.wait()
        if code:
            failed += 1
        print(f"  exited {name} code={code}", flush=True)

    total = sum(entry["pings"] for entry in STATS.values())
    best = max((entry["rate"] for entry in STATS.values()), default=0.0)
    if STATS:
        print("", flush=True)
        for name, entry in sorted(STATS.items()):
            print(f"  {name:<20} {entry['pings']:>6,} pings  {entry['rate']:>5.1f} msg/s", flush=True)
        print(f"  total pings       : {total:,}", flush=True)
        print(f"  best              : {best:.1f} msg/s per bot", flush=True)
    print(f"fleet nuke done — {len(children) - failed}/{len(children)} clean", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
