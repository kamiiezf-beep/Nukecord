"""Supervisor state machine, driven offline with a frozen clock.

    python tools/selftest_supervisor.py

No processes, no network: `web/server/supervisor.py` is a pure state machine
over a JSON file, so every decision here is exercised directly.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web" / "server"))

import supervisor as S  # noqa: E402

NOW = 1_800_000_000.0
FIXED = [NOW]
S._now = lambda: FIXED[0]

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


def fresh(tmp: Path, name="sup.json"):
    lines = []
    sup = S.Supervisor(tmp / name, emit=lambda text, level="info": lines.append((level, text)))
    return sup, lines


with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)

    print("=== blank state ===")
    sup, lines = fresh(tmp)
    check("starts disarmed", sup.state["enabled"] is False)
    check("no targets", sup.state["cycles_target"] == 0)
    check("decide is idle", sup.decide(now=NOW) == "idle")
    check("remaining is 0", sup.remaining() == 0)

    print("=== arm ===")
    spec = {"guild": "1", "bots": ["b1", "b2"], "channels": 10, "messages": 3, "cycles": 3, "interval": 60}
    sup.arm(spec)
    check("enabled", sup.state["enabled"] is True)
    check("target stored", sup.state["cycles_target"] == 3, str(sup.state["cycles_target"]))
    check("next_at cleared", sup.state["next_at"] == 0.0)
    check("armed note emitted", any("armed" in t for _, t in lines), str(lines[-1:]))
    check("decide spawns immediately", sup.decide(now=NOW) == "spawn")
    check("running wins over spawn", sup.decide(now=NOW, running=True) == "running")
    check("remaining is the target", sup.remaining() == 3, str(sup.remaining()))

    print("=== clean exit schedules the next cycle ===")
    sup.note_exit(0)
    check("attempts reset", sup.state["attempts"] == 0)
    check("next_at is one interval out", sup.state["next_at"] == NOW + 60, str(sup.state["next_at"]))
    check("waiting inside the interval", sup.decide(now=NOW + 59) == "waiting")
    check("spawns at the boundary", sup.decide(now=NOW + 60) == "spawn")
    check("clean note emitted", any("clean exit" in t for _, t in lines), str(lines[-1:]))

    print("=== a run started by hand does not promise a next cycle ===")
    sup, lines = fresh(tmp, "manual.json")
    sup.note_exit(0)
    check("no next-cycle promise", not any("next cycle" in t for _, t in lines), str(lines))
    check("next_at stays 0", sup.state["next_at"] == 0.0, str(sup.state["next_at"]))
    check("exit logged as idle", any("supervisor idle" in t for _, t in lines), str(lines[-1:]))
    before = sup.state["crashes"]
    sup.note_exit(1)
    check("a manual crash is still counted", sup.state["crashes"] == before + 1, str(sup.state["crashes"]))
    check("no retry promise", not any("retry" in t for _, t in lines), str(lines))
    check("next_at stays 0 after a crash", sup.state["next_at"] == 0.0, str(sup.state["next_at"]))

    print("=== crash walks the backoff ladder ===")
    sup, lines = fresh(tmp, "crash.json")
    sup.arm({"bots": ["b1"], "cycles": 0, "interval": 60})
    sup.note_exit(1)
    check("attempt 1", sup.state["attempts"] == 1, str(sup.state["attempts"]))
    check("backoff 15s", sup.state["backoff_s"] == 15.0, str(sup.state["backoff_s"]))
    check("crash counted", sup.state["crashes"] == 1)
    check("waiting", sup.decide(now=NOW) == "waiting")
    sup.note_exit(1)
    check("attempt 2 backoff 30s", sup.state["backoff_s"] == 30.0, str(sup.state["backoff_s"]))
    for _ in range(10):
        sup.note_exit(1)
    check("ladder tops out at 600s", sup.state["backoff_s"] == 600.0, str(sup.state["backoff_s"]))
    check("retry note names the attempt", any("retry" in t for _, t in lines), str(lines[-1:]))

    print("=== a clean exit clears the crash history ===")
    sup.note_exit(0)
    check("attempts cleared", sup.state["attempts"] == 0)
    check("backoff cleared", sup.state["backoff_s"] == 0.0)
    check("last_error cleared", sup.state["last_error"] == "")

    print("=== restart_pending is not a crash ===")
    sup, lines = fresh(tmp, "restart.json")
    sup.arm({"bots": ["b1"], "interval": 60})
    before = sup.state["crashes"]
    sup.state["restart_pending"] = True
    sup.note_exit(1)
    check("no crash recorded", sup.state["crashes"] == before, str(sup.state["crashes"]))
    check("next_at cleared", sup.state["next_at"] == 0.0)
    check("flag consumed", sup.state["restart_pending"] is False)

    print("=== a hand-pressed stop is not a crash ===")
    sup, lines = fresh(tmp, "stopped.json")
    sup.arm({"bots": ["b1"], "interval": 60})
    sup.note_exit(1)
    check("a real exit 1 arms a retry", sup.state["next_at"] > 0, str(sup.state["next_at"]))
    before = sup.state["crashes"]
    sup.note_exit(1, stopped=True)
    check("a stopped exit records no crash", sup.state["crashes"] == before, str(sup.state["crashes"]))
    check("a stopped exit clears attempts", sup.state["attempts"] == 0, str(sup.state["attempts"]))
    check("a stopped exit clears the backoff", sup.state["backoff_s"] == 0.0, str(sup.state["backoff_s"]))
    check("a stopped exit schedules nothing", sup.state["next_at"] == 0.0, str(sup.state["next_at"]))
    check("a stopped exit clears last_error", sup.state["last_error"] == "", sup.state["last_error"])
    check("the log says it was by hand", any("stopped by hand" in t for _, t in lines), str(lines[-2:]))

    print("=== quota wall rotates egress ===")
    sup, lines = fresh(tmp, "wall.json")
    sup.arm({"bots": ["b1"], "interval": 60, "egress": ["10.0.0.1", "10.0.0.2", "10.0.0.3"]})
    check("route starts at the first entry", sup.route() == "10.0.0.1", sup.route())
    sup.state["quota_hits"] = S.QUOTA_PRESSURE
    sup.note_exit(1)
    check("route moved", sup.route() == "10.0.0.2", sup.route())
    check("rotation counted", sup.state["egress"]["rotations"] == 1, str(sup.state["egress"]))
    check("quota hits reset", sup.state["quota_hits"] == 0)
    check("error names the wall", "quota wall" in sup.state["last_error"], sup.state["last_error"])
    check("rotation note emitted", any("egress rotated" in t for _, t in lines), str(lines[-1:]))
    sup.rotate()
    sup.rotate()
    check("rotation wraps", sup.route() == "10.0.0.1", sup.route())

    print("=== rotate with a single route is a no-op ===")
    sup, _ = fresh(tmp, "single.json")
    sup.arm({"bots": ["b1"], "egress": ["only"]})
    check("route unchanged", sup.rotate() == "only", sup.route())
    check("no rotation counted", sup.state["egress"]["rotations"] == 0)

    print("=== note_line: fleet summary ===")
    sup, _ = fresh(tmp, "fleet.json")
    sup.arm({"bots": ["b1", "b2"], "channels": 10, "messages": 3})
    sup.note_line("cycle 2 fleet (steady): 2/2 clean · 1,242 pings · 48.0 msg/s best · 17s")
    live = sup.state["live_cycle"]
    check("pings parsed", live.get("pings") == 1242, str(live.get("pings")))
    check("wall parsed", live.get("wall") == 17, str(live.get("wall")))
    check("mode parsed", live.get("mode") == "steady", str(live.get("mode")))
    check("clean count parsed", live.get("clean") == 2, str(live.get("clean")))
    check("in-cycle pings banked", sup.state["pings_cycle"] == 1242, str(sup.state["pings_cycle"]))

    print("=== note_line: verdict ===")
    sup.note_line("cycle 2 ok · guild GETFUCKED")
    check("cycle counted", sup.state["cycles_done"] == 1, str(sup.state["cycles_done"]))
    check("ok counted", sup.state["cycles_ok"] == 1, str(sup.state["cycles_ok"]))
    check("pings totaled", sup.state["pings_total"] == 1242, str(sup.state["pings_total"]))
    check("history appended", len(sup.state["history"]) == 1)
    check("live cycle cleared", sup.state["live_cycle"] == {})
    check("fails reset", sup.state["fails"] == 0)

    print("=== note_line: failing verdict ===")
    sup.note_line("cycle 3 NOT OK · verify: 2 channels missing")
    check("fail counted", sup.state["fails"] == 1, str(sup.state["fails"]))
    check("ok not counted", sup.state["cycles_ok"] == 1)

    print("=== note_line: quota chatter ===")
    before = sup.state["quota_hits"]
    sup.note_line("[fleet] 429 Too Many Requests on channel 4")
    check("429 counted", sup.state["quota_hits"] == before + 1, str(sup.state["quota_hits"]))
    sup.note_line("[fleet] 429 again")
    check("second 429 counted", sup.state["quota_hits"] == before + 2)

    print("=== note_line: guild ceiling lowers the budget ===")
    sup, lines = fresh(tmp, "ceiling.json")
    sup.arm({"bots": ["b1"], "channels": 46, "messages": 3})
    sup.note_line("cycle 1 verify failed (channels 12 < expected 46), healing")
    check("first miss does not act", sup.state["spec"]["channels"] == 46, str(sup.state["spec"]["channels"]))
    sup.note_line("cycle 2 verify failed (channels 12 < expected 46), healing")
    check("second miss lowers the budget", sup.state["spec"]["channels"] == 12, str(sup.state["spec"]["channels"]))
    check("restart requested", sup.state["restart"] is True)
    check("note explains it", any("ceiling learned" in t for _, t in lines), str(lines[-1:]))

    print("=== decide: failures stop the run ===")
    sup, lines = fresh(tmp, "stop.json")
    sup.arm({"bots": ["b1"], "cycles": 0})
    sup.state["fails"] = S.MAX_FAILS
    check("decide reports done", sup.decide(now=NOW) == "done", sup.decide(now=NOW))
    check("disarmed", sup.state["enabled"] is False)
    check("reason recorded", any("unverified cycles" in t for _, t in lines), str(lines[-1:]))

    print("=== decide: target reached ===")
    sup, lines = fresh(tmp, "target.json")
    sup.arm({"bots": ["b1"], "cycles": 2})
    sup.state["cycles_ok"] = 2
    check("decide reports done", sup.decide(now=NOW) == "done")
    check("disarmed", sup.state["enabled"] is False)
    check("reason is the target", any("target reached" in t for _, t in lines), str(lines[-1:]))

    print("=== progress ===")
    sup, _ = fresh(tmp, "progress.json")
    sup.arm({"bots": ["b1", "b2"], "channels": 10, "messages": 3, "cycles": 4})
    sup.state["cycles_ok"] = 2
    sup.state["pings_total"] = 600
    prog = sup.progress()
    check("counter shows the target", prog["counter"] == "2/4 cycles", prog["counter"])
    check("pct is 50", prog["pct"] == 50.0, str(prog["pct"]))
    check("per_cycle is bots*channels*messages", prog["per_cycle"] == 60, str(prog["per_cycle"]))
    check("line carries the pings", "600 pings" in prog["line"], prog["line"])

    print("=== persistence round trip ===")
    sup, _ = fresh(tmp, "roundtrip.json")
    sup.arm({"bots": ["b1"], "cycles": 3, "interval": 30})
    sup.note_exit(1)
    saved_exit = sup.state["last_exit"]
    saved_attempts = sup.state["attempts"]
    reloaded = S.Supervisor(tmp / "roundtrip.json")
    check("enabled survives", reloaded.state["enabled"] is True)
    check("spec survives", reloaded.state["spec"]["bots"] == ["b1"], str(reloaded.state["spec"]))
    check("attempts survive", reloaded.state["attempts"] == saved_attempts, str(reloaded.state["attempts"]))
    check("last_exit survives", reloaded.state["last_exit"] == saved_exit, f"{reloaded.state['last_exit']} vs {saved_exit}")

    print("=== unreadable state file falls back to blank ===")
    bad = tmp / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    sup = S.Supervisor(bad)
    check("blank on garbage", sup.state["enabled"] is False and sup.state["cycles_target"] == 0)

    print("=== next_move ===")
    sup, _ = fresh(tmp, "move.json")
    check("disarmed asks to arm", "arm the supervisor" in sup.next_move() or "pick a server" in sup.next_move(), sup.next_move())
    sup.arm({"bots": ["b1"], "cycles": 0})
    check("armed says spawning", "spawning" in sup.next_move(), sup.next_move())

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
