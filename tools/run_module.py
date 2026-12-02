"""
run_module.py — one module, one child per bot.

The panel's Modules view and the command line both come through here, so a
button click and a typed command start the same processes with the same
environment.

    python tools/run_module.py --module super_nuke --bots b1,b2 --guild 123
    python tools/run_module.py --module loop --set cycles=1
    python tools/run_module.py --module purge --dry-run

Why a launcher instead of spawning from the server directly: the control plane
tracks exactly one child and kills it as a tree. Fanning out inside the server
would mean N processes to track, N to stop, and N ways for one to be orphaned.
Here the launcher is the one child, it owns the fleet, and Stop kills the tree.

Every module honours GUILD_IDS (core.target_guilds), so --guild is the whole
scope of the run. Empty means every guild the token is in, which is what the
module did before the panel existed.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = ROOT / "functions"
sys.path.insert(0, str(ROOT / "tools"))

import modules as catalogue  # noqa: E402
from deploy import bot_roster, read_config  # noqa: E402
from paths import conf_dir  # noqa: E402


def parse_sets(pairs: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--set needs KEY=VALUE, got {pair!r}")
        key, _, value = pair.partition("=")
        values[key.strip()] = value.strip()
    return values


# The shapes the modules use to report what they sent. One line can match more
# than one, so the maximum on the line is the count - never the sum. The dash
# is an em dash in the modules' own output ("done — 120 webhook messages").
DASH = "-\u2013\u2014"
COUNT_SHAPES = (
    re.compile(r"'pings':\s*(\d+)"),
    re.compile(r"'messages':\s*(\d+)"),
    re.compile(r"\bsent\s+(\d[\d,]*)\s+messages\b"),
    re.compile(rf"\bdone\s*[{DASH}]\s*(\d[\d,]*)\s+webhook messages\b"),
    # Mass DM counts in its own unit: "done — 120 DMs".
    re.compile(rf"\bdone\s*[{DASH}]\s*(\d[\d,]*)\s+DMs?\b"),
    re.compile(r"(\d[\d,]*)\s+pings\b"),
    re.compile(r"(\d[\d,]*)\s+messages\b"),
)

# Loop reports per cycle, not a running total: "cycle done — 3 channels, 12
# messages". Summing those is the only way the total is the whole run.
CYCLE_RE = re.compile(rf"\bcycle done\s*[{DASH}]\s*\d+\s+channels?,\s*(\d[\d,]*)\s+messages\b")

# A scope the modules cannot match must be refused here, not filtered to
# nothing: `core.scope_ids()` keeps whatever it is handed and every module then
# finds no guild to work on.
GUILD_ID_RE = re.compile(r"[0-9]+")

# One high-water mark per bot. A bot reports its running total more than once
# (a phase dict per step, a summary at the end), and only the last one is the
# whole truth; summing every report would multiply the count by the lines.
STATS: dict[str, int] = {}
CYCLES: dict[str, int] = {}
STATS_LOCK = threading.Lock()


def note_counts(name: str, line: str) -> None:
    cycle = CYCLE_RE.search(line)
    if cycle:
        with STATS_LOCK:
            CYCLES[name] = CYCLES.get(name, 0) + int(cycle.group(1).replace(",", ""))
    best = 0
    for shape in COUNT_SHAPES:
        for raw in shape.findall(line):
            best = max(best, int(raw.replace(",", "")))
    if best <= 0:
        return
    with STATS_LOCK:
        if best > STATS.get(name, 0):
            STATS[name] = best


def bot_totals() -> dict[str, int]:
    """What each bot sent: its best running total, or the sum of its cycles."""
    keys = set(STATS) | set(CYCLES)
    return {key: max(STATS.get(key, 0), CYCLES.get(key, 0)) for key in sorted(keys)}


def relay(name: str, proc: subprocess.Popen) -> None:
    for line in iter(proc.stdout.readline, ""):
        if not line:
            break
        if line.strip():
            note_counts(name, line)
            print(f"[{name}] {line.rstrip()}", flush=True)
    proc.stdout.close()


def child_env(module: dict, bot: dict, index: int, count: int, guilds: str,
              config: Path, overrides: dict[str, str]) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "BOT_TOKEN": bot["token"],
        "NUKE_TOKEN": bot["token"],
        "CONFIG_PATH": str(config),
        "ACTIVE_FUNCTIONS_DIR": str(FUNCTIONS),
        "GUILD_IDS": guilds,
        "BOT_INDEX": str(index),
        "BOT_COUNT": str(count),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    })
    env.update(overrides)
    return env


def main() -> int:
    ap = argparse.ArgumentParser(description="run one attack module across the fleet")
    ap.add_argument("--module", required=True, help=f"one of: {', '.join(catalogue.ORDER)}")
    ap.add_argument("--bots", default="", help="comma separated roster keys; empty = every bot")
    ap.add_argument("--guild", "--guilds", dest="guild", default="",
                    help="guild id to scope to; empty = every guild")
    ap.add_argument("--config", default=None)
    ap.add_argument("--set", dest="sets", action="append", default=[],
                    help="module field, e.g. --set channels=250")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, spawn nothing")
    args = ap.parse_args()

    module = catalogue.get(args.module)
    if module is None:
        print(f"unknown module {args.module!r} — known: {', '.join(catalogue.ORDER)}", flush=True)
        return 2

    config = Path(args.config).resolve() if args.config else Path(
        os.environ.get("CONFIG_PATH") or (conf_dir() / "config.json")
    )
    if not config.is_file():
        print(f"no config at {config}", flush=True)
        return 2

    roster = bot_roster(read_config(config))
    if not roster:
        print("no bots configured", flush=True)
        return 2

    wanted = {part.strip() for part in args.bots.split(",") if part.strip()}
    if wanted:
        known = {bot["key"] for bot in roster}
        missing = sorted(wanted - known)
        if missing:
            # Same rule as env_for: a key that does not exist is a refusal, not
            # a smaller roster. `--bots b1,b9` used to run b1 and say nothing
            # about b9, so the run looked like the one that was asked for.
            print(f"no such bot(s): {', '.join(missing)} — known: {', '.join(sorted(known))}",
                  flush=True)
            return 2
        roster = [bot for bot in roster if bot["key"] in wanted]

    try:
        overrides = catalogue.env_for(module, parse_sets(args.sets))
    except ValueError as exc:
        print(str(exc), flush=True)
        return 2

    script = FUNCTIONS / module["script"]
    if not script.is_file():
        print(f"missing {script}", flush=True)
        return 2

    # A scope the modules cannot match fails closed but silently: `--guild
    # notanid` filtered every guild out and the run reported 0 with no reason
    # given. The API already refuses a bad id with a 400, so the launcher
    # refuses the same thing on the command line instead of running nothing.
    parts = [part.strip() for part in args.guild.split(",") if part.strip()]
    if args.guild.strip() and not parts:
        print(f"--guild had no server id in it: {args.guild!r}", flush=True)
        return 2
    junk = [part for part in parts if not GUILD_ID_RE.fullmatch(part)]
    if junk:
        print(f"--guild needs numeric discord ids, got {', '.join(junk)}", flush=True)
        return 2
    guilds = ",".join(parts)
    scope = f"{len(guilds.split(','))} guild(s)" if guilds else "every guild the bots are in"
    print(f"{module['name']} — {len(roster)} bot(s) · {scope}", flush=True)
    for key, value in overrides.items():
        print(f"  {key}={value}", flush=True)

    if args.dry_run:
        for index, bot in enumerate(roster):
            env = child_env(module, bot, index, len(roster), guilds, config, overrides)
            print(f"  would run [{bot['key']}] {sys.executable} -u {script}", flush=True)
            print(f"    GUILD_IDS={env['GUILD_IDS'] or '(all)'} BOT_INDEX={index}/{len(roster)}",
                  flush=True)
        return 0

    started = time.perf_counter()
    children: list[tuple[str, subprocess.Popen]] = []
    for index, bot in enumerate(roster):
        env = child_env(module, bot, index, len(roster), guilds, config, overrides)
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script)],
            cwd=str(FUNCTIONS),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        children.append((bot["key"], proc))

    threads = [
        threading.Thread(target=relay, args=(key, proc), daemon=True)
        for key, proc in children
    ]
    for thread in threads:
        thread.start()

    codes = []
    for key, proc in children:
        code = proc.wait()
        codes.append((key, code))
    for thread in threads:
        thread.join(timeout=5)

    elapsed = time.perf_counter() - started
    print(f"\n{module['name']} finished in {elapsed:.1f}s", flush=True)
    for key, code in codes:
        print(f"  {key}  exit {code}", flush=True)
    # The panel's headline stat is a fleet number. Per-bot lines only give it
    # the busiest bot, so the launcher prints the sum the same way nuke_fleet
    # does and the parser reads it as the authoritative value.
    totals = bot_totals()
    if totals:
        print("", flush=True)
        for key, value in totals.items():
            print(f"  {key:<20} {value:>6,} pings", flush=True)
        print(f"  total pings       : {sum(totals.values()):,}", flush=True)
    failed = [key for key, code in codes if code != 0]
    if failed:
        print(f"failed: {', '.join(failed)}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
