"""
selftest_autopilot.py — offline assertions for the autonomous loop's policy.

The live loop proves it can reach Discord; this proves it makes the right
decisions before it does. Phase selection and log parsing are pure functions,
so a throttled guild cannot hide a regression in either.

    python tools/selftest_autopilot.py

Exit 0 = every assertion held.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import autopilot  # noqa: E402
from autopilot import CLEAN, PHASE, PINGS, RATE, TOTAL, choose_phases  # noqa: E402

PASSED = 0
FAILED = 0

PHASES = ["rebrand", "purge", "create", "flood", "threads", "roles"]


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  ok   {label}")
    else:
        FAILED += 1
        print(f"  FAIL {label}{(' — ' + detail) if detail else ''}")


def test_phases() -> None:
    phases, mode = choose_phases(PHASES, steady=False, under=False, periodic=False)
    check("no-steady keeps every phase", phases == PHASES, str(phases))
    check("no-steady labels full", mode == "full", mode)

    phases, mode = choose_phases(PHASES, steady=True, under=False, periodic=False)
    check("steady drops purge", "purge" not in phases, str(phases))
    check("steady drops create", "create" not in phases, str(phases))
    check("steady keeps flood", "flood" in phases, str(phases))
    check("steady labels steady", mode == "steady", mode)

    phases, mode = choose_phases(PHASES, steady=True, under=True, periodic=False)
    check("under budget creates", "create" in phases, str(phases))
    check("under budget does not purge", "purge" not in phases, str(phases))
    check("under budget labels top-up", mode == "top-up", mode)

    phases, mode = choose_phases(PHASES, steady=True, under=False, periodic=True)
    check("periodic purges", "purge" in phases, str(phases))
    check("periodic creates", "create" in phases, str(phases))
    check("periodic labels full", mode == "full", mode)

    phases, mode = choose_phases(["flood"], steady=True, under=False, periodic=False)
    check("single-phase list survives", phases == ["flood"], str(phases))


def test_fleet_deadline() -> None:
    """The fleet takes its own children down before the caller gives up on it."""
    import threading
    import time

    import nuke_fleet

    check("a deadline sits inside the caller's", autopilot.fleet_deadline(900) == 880,
          str(autopilot.fleet_deadline(900)))
    check("a short timeout still gets a workable deadline",
          autopilot.fleet_deadline(10) == 30, str(autopilot.fleet_deadline(10)))
    check("no timeout means no deadline", autopilot.fleet_deadline(0) == 0,
          str(autopilot.fleet_deadline(0)))

    class _Proc:
        def __init__(self, running: bool) -> None:
            self.running = running
            self.killed = 0

        def poll(self):
            return None if self.running else 0

        def kill(self) -> None:
            self.killed += 1

    live, done = _Proc(True), _Proc(False)
    fired = threading.Event()
    started = time.perf_counter()
    nuke_fleet._expire([("b1", live), ("b2", done)], 0.05, fired)
    took = time.perf_counter() - started
    check("the deadline kills a live child", live.killed == 1, str(live.killed))
    check("a child that already exited is left alone", done.killed == 0, str(done.killed))
    check("the deadline raises its flag", fired.is_set())
    check("the deadline waits its time", took >= 0.05, f"{took:.2f}s")


def test_parsers() -> None:
    # Real child output shapes, copied from a fleet log.
    flood = (
        "[OMEGA] flood: {'channels': 178, 'messages': 1068, 'pings': 1068, "
        "'failed': 0, 'msg_per_s': 41.4}"
    )
    check("pings parser", PINGS.findall(flood) == ["1068"], str(PINGS.findall(flood)))
    check("rate parser", RATE.findall(flood) == ["41.4"], str(RATE.findall(flood)))

    clean = "fleet nuke done — 5/5 clean"
    check("clean parser", CLEAN.findall(clean) == [("5", "5")], str(CLEAN.findall(clean)))
    check("total parser", TOTAL.findall("  total pings       : 4,345") == ["4,345"])

    phases = PHASE.findall("[OMEGA] purge: {'channels': 25, 'deleted': 24, 'failed': 1}")
    check("phase parser", phases == [("purge", "{'channels': 25, 'deleted': 24, 'failed': 1}")],
          str(phases))


def test_config() -> None:
    base = {
        "bots": [{"token": "a"}, {"token": "b"}],
        "omega": {"channels": 250, "messages_per_channel": 10, "autonuke": True},
    }

    class Args:
        channels = 40
        messages = 3
        flood_concurrency = 32
        threads = 0

    cfg = autopilot.cycle_config(base, Args(), ["flood"])
    check("cycle config uses the cycle budget", cfg["omega"]["channels"] == 40)
    check("cycle config forces one-shot", cfg["omega"]["autonuke"] is False)
    check("cycle config skips threads", cfg["omega"]["thread_budget"] == 0)
    check("cycle config keeps the phase list", cfg["omega"]["phases"] == ["flood"])
    check("cycle config does not mutate the base", base["omega"]["channels"] == 250,
          str(base["omega"]["channels"]))


def main() -> int:
    print("autopilot selftest")
    test_phases()
    test_fleet_deadline()
    test_parsers()
    test_config()
    print(f"\n{PASSED} passed, {FAILED} failed")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
