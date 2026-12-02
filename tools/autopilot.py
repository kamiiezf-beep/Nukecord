"""
autopilot.py — run the fleet, read the guild back, heal, repeat.

This is the fully autonomous loop. One cycle is:

  1. run `nuke_fleet.py` against the target guild(s) with the current config
  2. parse every phase report and the ping totals out of the children's output
  3. run `verify.py` — a separate bot reads the guild back from Discord's side
  4. if the guild does not look like the config says it should, run a heal pass
     (rebrand + purge + create + flood only) and verify again
  5. append the cycle to a JSONL report and print one summary line

    python tools/autopilot.py --cycles 0 --interval 120 --guilds 157458...
    python tools/autopilot.py --cycles 3 --channels 120 --messages 6
    python tools/autopilot.py --dry-run

`--cycles 0` loops until interrupted; a Ctrl+C finishes the cycle it is in,
writes the summary, and exits cleanly. Exit code 0 means every cycle verified.
Nothing here invents a new pipeline — it composes the two tools that already
know how to do their jobs.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import deploy  # noqa: E402

FLEET = ROOT / "tools" / "nuke_fleet.py"
VERIFY = ROOT / "tools" / "verify.py"

PHASE = re.compile(r"\[OMEGA\] ([a-z_]+): (\{[^}]*\})")
PINGS = re.compile(r"'pings':\s*(\d+)")
RATE = re.compile(r"'msg_per_s':\s*([\d.]+)")
TOTAL = re.compile(r"total pings\s*:\s*([\d,]+)")
CLEAN = re.compile(r"fleet nuke done — (\d+)/(\d+) clean")

# Healing does not purge: create tops up to the budget by name, so a shortfall
# is fixed by adding channels, not by deleting the guild first. Purging inside a
# heal is what turned a one-channel gap into a five-minute cycle.
HEAL_PHASES = ["rebrand", "create", "flood"]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log(message: str) -> None:
    print(f"[AUTO] {message}", flush=True)


def cycle_config(base: dict, args, phases: list[str]) -> dict:
    """A copy of the live config with this cycle's budget and phase list."""
    cfg = json.loads(json.dumps(base))
    omega = cfg.setdefault("omega", {})
    omega.update(
        {
            "channels": args.channels,
            "messages_per_channel": args.messages,
            "flood_concurrency": args.flood_concurrency,
            # Threads are purged at the top of every cycle, so creating a full
            # budget each pass just parks the loop in a 289-second bucket for
            # something that dies in the next purge. Off by default; --threads
            # turns it back on for a cycle that wants them.
            "thread_budget": args.threads,
            "autonuke": False,
            "ban_members": False,
            "mass_dm": False,
            "god_role": False,
            "leave_after": False,
            "phases": phases,
        }
    )
    return cfg


def fleet_deadline(timeout: float) -> float:
    """The fleet's own deadline, a margin inside this process's timeout.

    nuke_fleet owns the omega children; a subprocess timeout here can only kill
    nuke_fleet itself, because the gateways are grandchildren and Windows does
    not walk down a TerminateProcess. So the fleet is told to expire first - it
    takes its children with it, exits 3, and this process sees a finished run
    rather than a corpse followed by orphans.
    """
    if not timeout or timeout <= 0:
        return 0.0
    return max(30.0, timeout - 20.0)


def run_fleet(cfg: dict, guilds: str, timeout: float) -> dict:
    """Spawn the fleet, relay nothing, and return the parsed result."""
    path = Path(os.environ.get("TEMP", ".")) / "opencode" / "autopilot_cycle.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    cmd = [sys.executable, "-u", str(FLEET), "--config", str(path)]
    if guilds:
        cmd += ["--guilds", guilds]
    deadline = fleet_deadline(timeout)
    if deadline:
        cmd += ["--max-seconds", f"{deadline:.0f}"]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")

    started = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        # A hung cycle must not kill the loop; the next cycle starts clean.
        return {
            "code": -1,
            "wall": round(timeout, 1),
            "pings": 0,
            "best_rate": 0.0,
            "clean": 0,
            "bots": 0,
            "phases": {},
            "tail": ["fleet timed out"],
        }
    wall = time.perf_counter() - started
    out = proc.stdout or ""

    phases: dict[str, dict] = {}
    for name, blob in PHASE.findall(out):
        try:
            phases[name] = ast.literal_eval(blob)
        except (ValueError, SyntaxError):
            phases[name] = {"unparsed": blob[:120]}

    pings = sum(int(n) for n in PINGS.findall(out))
    total = TOTAL.search(out)
    if total:
        pings = int(total.group(1).replace(",", ""))
    rates = [float(r) for r in RATE.findall(out)]
    clean = CLEAN.search(out)
    clean_pair = (int(clean.group(1)), int(clean.group(2))) if clean else (0, 0)

    return {
        "code": proc.returncode,
        "wall": round(wall, 1),
        "pings": pings,
        "best_rate": max(rates, default=0.0),
        "clean": clean_pair[0],
        "bots": clean_pair[1],
        "phases": phases,
        "tail": out.strip().splitlines()[-3:],
    }


def run_verify(cfg: dict, guilds: str, args, timeout: float) -> dict:
    cmd = [sys.executable, "-u", str(VERIFY), "--json", "--timeout", "40"]
    if guilds:
        cmd += ["--guild", guilds.split(",")[0]]
    if args.expect_channels:
        cmd += ["--expect-channels", str(args.expect_channels)]
    if args.expect_name:
        cmd += ["--expect-name", args.expect_name]
    if args.expect_description:
        cmd += ["--expect-description", args.expect_description]
    if args.expect_icon:
        cmd.append("--expect-icon")
    if args.expect_topics:
        cmd.append("--expect-topics")

    path = Path(os.environ.get("TEMP", ".")) / "opencode" / "autopilot_verify.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    cmd += ["--config", str(path)]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "problems": ["verify timed out"]}

    body = proc.stdout or ""
    start = body.find("{")
    if start < 0:
        return {"ok": False, "problems": [f"verify printed nothing usable: {body[:160]}"]}
    try:
        data = json.loads(body[start:])
    except json.JSONDecodeError:
        return {"ok": False, "problems": ["verify output was not JSON"]}
    data["ok"] = bool(data.get("ok"))
    return data


def choose_phases(phase_list: list[str], *, steady: bool, under: bool, periodic: bool):
    """Which phases a cycle runs, and the label for the log.

    Pure on purpose: the steady/full policy is the part a live run cannot
    isolate (a throttled guild looks the same either way), so it gets asserted
    offline in ``tools/selftest_autopilot.py``.
    """
    purge = (not steady) or periodic
    create = (not steady) or under or periodic
    phases = [
        phase for phase in phase_list
        if (phase != "purge" or purge) and (phase != "create" or create)
    ]
    mode = "full" if purge else ("top-up" if create else "steady")
    return phases, mode


def cycle(base: dict, args, index: int, last_channels: int | None = None) -> dict:
    _log(f"cycle {index} starting")
    # Steady state: the guild is already at the channel budget, so purging and
    # re-creating 120 channels every pass just burns Discord's delete bucket —
    # a full purge can sit for minutes once the bucket is warm, and nothing the
    # cycle is trying to prove needs the churn. Run a full pass on the first
    # cycle, every --full-every cycles, and whenever the guild is under budget.
    #
    # On the first cycle there is no previous read-back, so take one instead of
    # guessing: a blind full pass against a guild that is already at budget is
    # the most expensive mistake the loop can make.
    if args.steady and last_channels is None:
        probe = run_verify(
            cycle_config(base, args, args.phase_list), args.guilds, args, args.verify_timeout
        )
        last_channels = (probe.get("facts") or {}).get("channels")
    under = last_channels is not None and last_channels < args.channels
    periodic = bool(args.full_every) and index % args.full_every == 0
    phases, mode = choose_phases(
        args.phase_list, steady=args.steady, under=under, periodic=periodic
    )
    cfg = cycle_config(base, args, phases)
    fleet = run_fleet(cfg, args.guilds, args.fleet_timeout)
    _log(
        f"cycle {index} fleet ({mode}): "
        f"{fleet['clean']}/{fleet['bots']} clean · "
        f"{fleet['pings']:,} pings · {fleet['best_rate']:.1f} msg/s best · "
        f"{fleet['wall']:.0f}s"
    )

    verify = run_verify(cfg, args.guilds, args, args.verify_timeout)
    healed = False
    if not verify.get("ok") and args.heal:
        _log(f"cycle {index} verify failed ({verify.get('problems')}), healing")
        heal_cfg = cycle_config(base, args, HEAL_PHASES)
        heal_cfg["omega"]["channels"] = max(args.channels, args.expect_channels or 0)
        run_fleet(heal_cfg, args.guilds, args.fleet_timeout)
        verify = run_verify(heal_cfg, args.guilds, args, args.verify_timeout)
        healed = True
        _log(f"cycle {index} after heal: {'ok' if verify.get('ok') else verify.get('problems')}")

    facts = verify.get("facts") or {}
    messages = verify.get("messages") or {}
    return {
        "cycle": index,
        "at": _now(),
        "fleet": fleet,
        "verify_ok": verify.get("ok"),
        "problems": verify.get("problems") or [],
        "healed": healed,
        "guild": facts.get("name"),
        "channels": facts.get("channels"),
        "roles": facts.get("roles"),
        "sampled_messages": messages.get("sampled_messages"),
        "sampled_pings": messages.get("sampled_pings"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="autonomous fleet loop")
    ap.add_argument("--config", default=None)
    ap.add_argument("--guilds", default="")
    ap.add_argument("--cycles", type=int, default=0, help="0 = until interrupted")
    ap.add_argument("--interval", type=float, default=120.0, help="seconds between cycles")
    ap.add_argument("--channels", type=int, default=120)
    ap.add_argument("--messages", type=int, default=6)
    ap.add_argument("--flood-concurrency", type=int, default=64)
    ap.add_argument("--threads", type=int, default=0,
                    help="threads per cycle; 0 = skip (they are purged next pass anyway)")
    ap.add_argument("--expect-channels", type=int, default=0)
    ap.add_argument("--expect-name", default="")
    ap.add_argument("--expect-description", default="")
    ap.add_argument("--expect-icon", action="store_true")
    ap.add_argument("--expect-topics", action="store_true")
    ap.add_argument("--phases", default="rebrand,purge,create,flood,threads,roles")
    ap.add_argument("--no-heal", dest="heal", action="store_false")
    ap.add_argument("--fleet-timeout", type=float, default=900.0)
    ap.add_argument("--verify-timeout", type=float, default=120.0)
    ap.add_argument("--max-failures", type=int, default=5,
                    help="stop after this many consecutive unverified cycles; 0 = never")
    ap.add_argument("--steady", action="store_true", default=True,
                    help="skip purge/create when the guild is already at budget")
    ap.add_argument("--no-steady", dest="steady", action="store_false")
    ap.add_argument("--full-every", type=int, default=10,
                    help="run a full purge/create pass every N cycles; 0 = first cycle only")
    ap.add_argument("--report", default=None, help="JSONL path; default temp/opencode/autopilot.jsonl")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    args.phase_list = [p.strip() for p in args.phases.split(",") if p.strip()]
    base = deploy.read_config(args.config)
    if not base.get("bots"):
        print("no bots in config", file=sys.stderr)
        return 1

    report = Path(
        args.report
        or Path(os.environ.get("TEMP", ".")) / "opencode" / "autopilot.jsonl"
    )
    report.parent.mkdir(parents=True, exist_ok=True)

    if args.dry_run:
        cfg = cycle_config(base, args, args.phase_list)
        print(json.dumps(
            {
                "guilds": args.guilds or "(every guild)",
                "cycles": args.cycles or "until interrupted",
                "interval": args.interval,
                "phases": args.phase_list,
                "omega": cfg["omega"],
                "report": str(report),
                "bots": [bot["name"] for bot in deploy.bot_roster(base)],
            },
            indent=2,
        ))
        return 0

    _log(f"autopilot armed — report {report}")
    results: list[dict] = []
    failures = 0
    index = 0
    last_channels: int | None = None
    try:
        while args.cycles == 0 or index < args.cycles:
            index += 1
            try:
                result = cycle(base, args, index, last_channels)
            except Exception as exc:  # noqa: BLE001 - one bad cycle is not the end
                _log(f"cycle {index} crashed: {type(exc).__name__}: {exc}")
                result = {
                    "cycle": index,
                    "at": _now(),
                    "error": f"{type(exc).__name__}: {exc}",
                    "fleet": {"pings": 0, "clean": 0, "bots": 0, "best_rate": 0.0},
                    "verify_ok": False,
                    "problems": [f"{type(exc).__name__}: {exc}"],
                    "healed": False,
                    "guild": None,
                    "channels": None,
                    "roles": None,
                    "sampled_messages": None,
                    "sampled_pings": None,
                }
            results.append(result)
            last_channels = result.get("channels") or last_channels
            with report.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(result) + "\n")
            verdict = "ok" if result["verify_ok"] else "NOT OK"
            _log(
                f"cycle {index} {verdict} · guild {result['guild']!r} · "
                f"{result['channels']} channels · {result['sampled_pings']} pings in sample"
            )
            if result["verify_ok"]:
                failures = 0
            else:
                failures += 1
                # An unattended loop that cannot verify is just burning the
                # guild and the rate limit; stop and leave the log behind.
                if args.max_failures and failures >= args.max_failures:
                    _log(f"{failures} consecutive unverified cycles — stopping")
                    break
            if args.cycles and index >= args.cycles:
                break
            _log(f"sleeping {args.interval:.0f}s")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        _log("interrupted — finishing up")

    good = sum(1 for r in results if r["verify_ok"])
    total_pings = sum(r["fleet"]["pings"] for r in results)
    print("", flush=True)
    print(f"cycles       : {len(results)} ({good} verified)", flush=True)
    print(f"total pings  : {total_pings:,}", flush=True)
    print(f"report       : {report}", flush=True)
    return 0 if results and good == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
