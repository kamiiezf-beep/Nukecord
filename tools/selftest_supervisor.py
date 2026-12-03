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

    print("=== a fresh arm starts its own count ===")
    # The live probe finished a 1-cycle run, then armed another 1-cycle run:
    # cycles_ok was still 1, so remaining() answered 0 and autopilot was spawned
    # with --cycles 0, which means "until stopped". A new arm is a new run.
    sup, lines = fresh(tmp, "rearm.json")
    sup.arm({"bots": ["b1"], "cycles": 1, "interval": 30})
    sup.note_line("cycle 1 ok · guild GETFUCKED · 3 channels")
    sup.note_exit(0)
    check("the finished run counted its cycle", sup.state["cycles_ok"] == 1,
          str(sup.state["cycles_ok"]))
    sup.state["ceiling"] = {"value": 12, "seen": 1, "want": 46}
    sup.state["restart"] = True
    sup.arm({"bots": ["b1"], "cycles": 1, "interval": 30})
    check("a new arm clears the cycle count", sup.state["cycles_ok"] == 0, str(sup.state["cycles_ok"]))
    check("a new arm clears the done count", sup.state["cycles_done"] == 0, str(sup.state["cycles_done"]))
    check("remaining is the new target", sup.remaining() == 1, str(sup.remaining()))
    check("the new run spawns", sup.decide(now=NOW) == "spawn", sup.decide(now=NOW))
    check("a new arm clears the last exit", sup.state["last_exit"] is None, str(sup.state["last_exit"]))
    check("a new arm clears the learned ceiling", sup.state["ceiling"] == {}, str(sup.state["ceiling"]))
    check("a new arm clears a restart request", sup.state["restart"] is False, str(sup.state["restart"]))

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

    # A DM flood or a webhook cycle lands a different number of pings than the
    # guild product. Once a cycle has measured one, that measurement is what the
    # bar divides by - otherwise the estimate describes a cycle nobody ran.
    sup.state["last_cycle"] = {"pings": 7, "wall": 30}
    prog = sup.progress()
    check("a measured cycle wins over the product", prog["per_cycle"] == 7, str(prog["per_cycle"]))
    check("the estimate is capped by the measured cycle",
          prog["in_cycle"] <= 7, str(prog["in_cycle"]))
    check("pct stays inside the cycle", prog["pct"] <= 75.0, str(prog["pct"]))
    sup.state["last_cycle"] = {}
    check("with no measurement the product is back",
          sup.progress()["per_cycle"] == 60, str(sup.progress()["per_cycle"]))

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

    print("=== retries: the default budget is twenty ===")
    sup, lines = fresh(tmp, "retries.json")
    sup.arm({"bots": ["b1"], "cycles": 0})
    check("an armed spec with no retries field reads as 20", sup.retries() == 20, str(sup.retries()))
    check("attempts start at zero", sup.state["attempts"] == 0)

    print("=== retries: a crash costs one and schedules the next ===")
    sup.note_exit(1)
    check("attempt counted", sup.state["attempts"] == 1, str(sup.state["attempts"]))
    check("still armed", sup.state["enabled"] is True)
    check("the log names the budget", any("retry 1/20" in t for _, t in lines),
          str([t for _, t in lines][-1:]))
    check("next_move shows the budget", "1/20" in sup.next_move(), sup.next_move())

    print("=== retries: a clean exit forgives the whole budget ===")
    sup.note_exit(0)
    check("attempts forgiven", sup.state["attempts"] == 0, str(sup.state["attempts"]))

    print("=== retries: a custom budget stops the loop ===")
    sup, lines = fresh(tmp, "retry-stop.json")
    sup.arm({"bots": ["b1"], "cycles": 0, "retries": 3})
    check("the spec's budget is used", sup.retries() == 3, str(sup.retries()))
    for _ in range(2):
        sup.note_exit(1)
        FIXED[0] += 3600  # step past each backoff so the next crash is allowed
    check("two retries still armed", sup.state["enabled"] is True and sup.state["attempts"] == 2,
          f"enabled={sup.state['enabled']} attempts={sup.state['attempts']}")
    FIXED[0] += 3600
    sup.note_exit(1)
    check("the third retry is still allowed", sup.state["attempts"] == 3)
    FIXED[0] += 3600
    sup.note_exit(1)
    check("the fourth crash stops the run", sup.state["enabled"] is False)
    check("no retry is promised", sup.state["next_at"] == 0.0, str(sup.state["next_at"]))
    check("the error names the budget", "3 retries spent" in sup.state["last_error"],
          sup.state["last_error"])
    check("one line says it gave up", any("giving up after 3 retries" in t for _, t in lines),
          str([t for _, t in lines][-1:]))
    check("next_move says how to recover", "re-arm" in sup.next_move(), sup.next_move())

    print("=== retries: one retry is singular, and a killed process is a real code ===")
    sup, lines = fresh(tmp, "retry-one.json")
    sup.arm({"bots": ["b1"], "cycles": 0, "retries": 1})
    sup.note_exit(1)
    check("the first crash is retried", sup.state["enabled"] is True, str(sup.state["enabled"]))
    FIXED[0] += 3600
    # Windows reports a killed process as unsigned 4294967295.
    sup.note_exit(4294967295)
    check("an unsigned kill normalises to -1", sup.state["last_exit"] == -1, str(sup.state["last_exit"]))
    check("the budget is spent", sup.state["enabled"] is False)
    check("one retry reads singular", "1 retry spent" in sup.state["last_error"],
          sup.state["last_error"])
    check("next_move is singular too", "1 retry spent" in sup.next_move(), sup.next_move())

    print("=== reset clears the crash, not just the counters ===")
    sup, _ = fresh(tmp, "reset-clean.json")
    sup.arm({"bots": ["b1"], "cycles": 0, "retries": 3})
    sup.note_exit(9)
    check("a crash is on the record", sup.state["last_error"] == "exit 9", sup.state["last_error"])
    sup.reset_counters()
    check("the counters are zero", (sup.state["attempts"], sup.state["crashes"]) == (0, 0),
          f'{sup.state["attempts"]}/{sup.state["crashes"]}')
    check("the error is gone", sup.state["last_error"] == "", repr(sup.state["last_error"]))
    check("the backoff is gone", sup.state["backoff_s"] == 0.0, str(sup.state["backoff_s"]))
    check("the last exit is gone", sup.state["last_exit"] is None, str(sup.state["last_exit"]))
    check("the budget survives a reset", sup.retries() == 3, str(sup.retries()))
    check("reset does not re-arm", sup.state["enabled"] is True)

    print("=== retries: zero means no retry at all ===")
    sup, lines = fresh(tmp, "retry-zero.json")
    sup.arm({"bots": ["b1"], "cycles": 0, "retries": 0})
    sup.note_exit(1)
    check("the first crash stops", sup.state["enabled"] is False)
    check("it is phrased as no retries", any("giving up after 0 retries" in t for _, t in lines),
          str([t for _, t in lines][-1:]))

    print("=== retries: the budget can move while armed ===")
    sup, lines = fresh(tmp, "retry-live.json")
    sup.arm({"bots": ["b1"], "cycles": 0})
    sup.set_retries(5)
    check("the spec carries it", sup.state["spec"]["retries"] == 5, str(sup.state["spec"].get("retries")))
    check("still armed", sup.state["enabled"] is True)
    check("the change is announced", any("retry budget set to 5" in t for _, t in lines),
          str([t for _, t in lines][-1:]))
    sup.set_retries(-3)
    check("a negative budget floors at 0", sup.retries() == 0, str(sup.retries()))
    sup.set_retries(9999)
    check("an absurd budget caps", sup.retries() == S.RETRY_MAX, str(sup.retries()))
    sup.set_retries("lots")
    check("junk falls back to the default", sup.retries() == S.DEFAULT_RETRIES, str(sup.retries()))

    print("=== retries: pressing Stop is not a crash ===")
    sup, _ = fresh(tmp, "retry-stop-hand.json")
    sup.arm({"bots": ["b1"], "cycles": 0, "retries": 2})
    sup.note_exit(1)
    spent = sup.state["attempts"]
    sup.note_exit(1, stopped=True)
    check("stopping does not spend an attempt", sup.state["attempts"] == 0,
          f"{spent} -> {sup.state['attempts']}")
    check("stopping does not arm a backoff", sup.state["next_at"] == 0.0, str(sup.state["next_at"]))
    check("stopping does not clear the budget", sup.retries() == 2, str(sup.retries()))

    print("=== next_move ===")
    sup, _ = fresh(tmp, "move.json")
    check("disarmed asks to arm", "arm the supervisor" in sup.next_move() or "pick a server" in sup.next_move(), sup.next_move())
    sup.arm({"bots": ["b1"], "cycles": 0})
    check("armed says spawning", "spawning" in sup.next_move(), sup.next_move())

    print("=== a damaged state file cannot kill the panel ===")
    # supervisor.json is a file on disk: a hand edit, a save cut short by a power
    # loss, a restored backup. Every reader took the numbers raw, so one bad value
    # turned every /api/state poll into a 500 for as long as the file stayed — a
    # panel that could not be opened, never mind repaired from the UI.
    ruin = [
        ("channels is a word", {"spec": {"channels": "lots"}}),
        ("messages is a list", {"spec": {"messages": ["a"]}}),
        ("bot_count is an object", {"spec": {"bot_count": {"n": 1}}}),
        ("retries is infinity", {"spec": {"retries": float("inf")}}),
        ("interval is a word", {"spec": {"interval": "soon"}}),
        ("history holds a string", {"history": ["nope"]}),
        ("a history row is a number", {"history": [1, None]}),
        ("last_cycle is a list", {"last_cycle": []}),
        ("live_cycle is a string", {"live_cycle": "running"}),
        ("live pings is infinity", {"live_cycle": {"pings": float("inf")}}),
        ("egress is a list", {"egress": []}),
        ("the wall clock is infinity", {"next_at": float("inf")}),
        ("the backoff is NaN", {"backoff_s": float("nan")}),
        ("an armed stamp is NaN", {"armed_at": float("nan")}),
        ("the last exit is a word", {"last_exit": "crash"}),
    ]
    for label, payload in ruin:
        path = tmp / "ruined.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        try:
            broken = S.Supervisor(path)
            blob = json.dumps(broken.snapshot({"running": True, "started": NOW - 5}))
            # Infinity and NaN are not JSON: the browser's res.json() rejects the
            # whole payload, so one bad float blanks every meter at once.
            clean = "Infinity" not in blob and "NaN" not in blob
            broken.decide(now=NOW)
            broken.remaining()
            broken.progress({"running": True, "started": NOW - 5})
            broken.note_exit(0)
            outcome = "ok" if clean else "non-finite number escaped into the payload"
        except Exception as exc:  # noqa: BLE001 - the point is that nothing escapes
            outcome = f"{type(exc).__name__}: {exc}"
        check(f"a ruined state survives: {label}", outcome == "ok", outcome)

    check("clamp_retries refuses infinity", S.clamp_retries(float("inf")) == S.DEFAULT_RETRIES,
          str(S.clamp_retries(float("inf"))))
    check("clamp_retries reads a numeric string", S.clamp_retries("7") == 7, str(S.clamp_retries("7")))

    # Notepad's "UTF-8" writes a BOM, and a plain utf-8 read of one raises. The
    # loop came back blank — counters, target, spec all zero — as if the operator
    # had never armed it.
    bom_path = tmp / "bom.json"
    bom_path.write_text(json.dumps({"enabled": True, "cycles_target": 4}), encoding="utf-8-sig")
    bom = S.Supervisor(bom_path)
    check("a BOM on the state file does not blank it", bom.state["cycles_target"] == 4,
          str(bom.state["cycles_target"]))
    check("and it stays armed", bom.state["enabled"] is True)

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
