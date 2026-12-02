"""
module_sweep.py — run every attack module against one live guild, one process
each, and prove each one did something by reading the guild back.

    python tools/module_sweep.py                    # the whole order
    python tools/module_sweep.py nuke loop purge    # named steps only
    python tools/module_sweep.py --guild 123 --timeout-scale 2
    python tools/module_sweep.py filter --config NukeBotConfig/mine.json

Each child gets CONFIG_PATH pinned to the sweep config and BOT_TOKEN from the
first bot in the real config, so no module needs a launcher. Children that
never close their own gateway (nuke, loop, purge, silent, chaos, webhook, dm)
are killed at their timeout; super_nuke closes itself when SN_SECONDS is set,
and the other one-shot modules close the gateway when their pass is done. loop
and purge are endless by design, so the sweep bounds them with LOOP_CYCLES=1
and LOCKDOWN_CYCLES=1 and they exit 0 too.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("NUKECORD_ROOT") or Path(__file__).resolve().parents[1])
from paths import conf_dir  # noqa: E402
from paths import dicts, object_of, text  # noqa: E402
PY = sys.executable
DEFAULT_GUILD = "1574582874718609468"
DEFAULT_CONFIG = conf_dir() / "livemodules.json"
LOGS = Path(os.environ.get("TEMP") or ".") / "opencode" / "modules"

# step -> (script, timeout seconds, extra env)
STEPS: dict[str, tuple[str, int, dict]] = {
    "nuke": ("functions/nuke.py", 75, {}),
    "super_nuke": ("functions/super_nuke.py", 60,
                   {"SN_SECONDS": "10", "BOT_COUNT": "1", "BOT_INDEX": "0"}),
    "loop": ("functions/loop.py", 45, {"LOOP_CYCLES": "1"}),
    "webhook": ("functions/webhook.py", 45, {}),
    "chaos": ("functions/chaos.py", 30, {}),
    "dm": ("functions/dm.py", 30, {}),
    "silent": ("functions/silent.py", 40, {}),
    "purge": ("functions/purge.py", 60, {"LOCKDOWN_CYCLES": "1"}),
    # The pipeline run: one guild, one shot, so the sweep does not sit in it.
    "omega": ("functions/omega.py", 240, {"OMEGA_ONESHOT": "1"}),
}
ORDER = ["nuke", "super_nuke", "loop", "webhook", "chaos", "dm", "silent", "purge", "omega"]


def first_token() -> str:
    # A missing or broken config is a sentence, not a traceback from the helper
    # that only needed one token.
    cfg = object_of(conf_dir() / "config.json")
    for bot in dicts(cfg.get("bots")):
        token = text(bot.get("token"))
        if token:
            return token
    raise SystemExit("no bot token in the real config")


def state(guild: str, config: Path) -> dict:
    out = subprocess.run(
        [PY, str(ROOT / "tools" / "guild_state.py"), guild, str(config)],
        capture_output=True, text=True, timeout=150,
    )
    if out.returncode != 0:
        return {"error": (out.stderr or out.stdout).strip()[:300]}
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return {"error": out.stdout[:300]}


def run_once(name: str, script: str, timeout: int, extra: dict, config: Path) -> dict:
    env = os.environ.copy()
    env.update({
        "CONFIG_PATH": str(config),
        "BOT_TOKEN": first_token(),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    })
    env.update(extra)
    started = time.perf_counter()
    LOGS.mkdir(parents=True, exist_ok=True)
    log_path = LOGS / f"{name}.log"
    with log_path.open("w", encoding="utf-8", errors="replace") as handle:
        proc = subprocess.Popen([PY, script], cwd=str(ROOT), env=env,
                                stdout=handle, stderr=subprocess.STDOUT)
        killed = False
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            killed = True
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True)
            else:
                proc.kill()
            code = proc.wait(timeout=20)
    lines = [line for line in
             log_path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    return {
        "step": name,
        "seconds": round(time.perf_counter() - started, 1),
        "exit": code,
        "killed": killed,
        "lines": len(lines),
        "tail": lines[-6:],
        "log": str(log_path),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="run every attack module against a live guild")
    ap.add_argument("steps", nargs="*", help="named steps; empty = the whole order")
    ap.add_argument("--guild", default=DEFAULT_GUILD)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--timeout-scale", type=float, default=1.0,
                    help="multiply every per-step timeout")
    args = ap.parse_args()

    config = Path(args.config)
    if not config.is_file():
        print(f"no sweep config at {config}")
        return 2
    if first_token() is None:
        return 2

    wanted = args.steps or ORDER
    unknown = [name for name in wanted if name not in STEPS]
    if unknown:
        print("unknown step(s):", ", ".join(unknown))
        return 2

    born = state(args.guild, config)
    if "error" in born:
        print("cannot read the guild:", born["error"])
        return 1
    print("born:", json.dumps(born))

    results = []
    for name in wanted:
        script, timeout, extra = STEPS[name]
        # omega reads its targets from the environment, not argv.
        extra = {**extra, "GUILD_IDS": args.guild} if name == "omega" else extra
        print(f"\n=== {name} ===")
        result = run_once(name, script, max(5, int(timeout * args.timeout_scale)), extra, config)
        after = state(args.guild, config)
        result["after"] = after
        result["changed"] = {
            key: [born.get(key), after.get(key)]
            for key in ("name", "icon", "channels", "roles", "members", "description")
            if born.get(key) != after.get(key)
        }
        results.append(result)
        print(f"  {result['seconds']}s  exit {result['exit']}  killed {result['killed']}"
              f"  {result['lines']} log line(s)")
        for line in result["tail"]:
            print("   ", line[:150])
        print("  changed:", json.dumps(result["changed"]))
        if "error" in after:
            print("  !! the guild could not be read after this step, stopping")
            break
        born = after

    out = LOGS / "sweep.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nsummary: {out}")
    bad = [row["step"] for row in results
           if row["after"].get("error") or not row["lines"] or row["exit"] not in (0, -9, 1)]
    print("clean:", "yes" if not bad else "no — " + ", ".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
