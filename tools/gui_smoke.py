"""
gui_smoke.py — build the console, open the Deploy tab, drive it headless.

Driven through the real Tk main loop because `after(0, ...)` from a worker
thread is only legal while the main loop is running — the same condition the
panel lives under when an operator is using it.

    python tools/gui_smoke.py
    python tools/gui_smoke.py --grant

`--grant` forces one bot to look absent for the duration of the test (memory
only — nothing is kicked) and lets the panel run its real grant + confirm cycle,
so the worker thread, the per-bot log lines and the re-check path are all
exercised against live Discord.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import gui  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grant", action="store_true")
    ap.add_argument("--guild", default="", help="guild id to select for the grant test")
    ap.add_argument("--hold", type=float, default=0.0, help="seconds to keep the window open")
    ap.add_argument(
        "--nuke", default="", metavar="CONFIG",
        help="fire the NUKE button for real against this (bounded) config file",
    )
    ap.add_argument(
        "--auto", default="", metavar="CONFIG",
        help="arm AUTOPILOT and fire NUKE for one bounded cycle (set "
             "NUKECORD_AUTOPILOT_CYCLES=1 so the loop terminates)",
    )
    args = ap.parse_args()

    app = gui.ConfigBuilder()
    state = {"phase": "load", "waited": 0.0, "target": args.guild, "bot": "", "fired": False}

    def pick_target() -> str:
        if state["target"] in app._dp_rows:
            return state["target"]
        bots = app._dp_state.get("bots") or {}
        scored = []
        for gid in app._dp_rows:
            score = sum(1 for r in bots.values() if gid in (r.get("guild_ids") or set()))
            scored.append((score, gid))
        scored.sort(reverse=True)
        return scored[0][1] if scored else ""

    def report() -> None:
        accounts = app._dp_state.get("accounts") or {}
        derived = app._dp_state.get("bots") or {}
        alive = [k for k, v in derived.items() if v.get("ok")]

        print(f"accounts loaded  : {len(accounts)}")
        for record in accounts.values():
            print(
                f"  {record.get('label', '?'):<18} ok={record.get('ok')!s:<5} "
                f"manageable={len(record.get('manageable') or []):<3} "
                f"{record.get('error', '')}"
            )
        print(f"bots alive       : {len(alive)}/{len(derived)}")
        print(f"server rows      : {len(app._dp_rows)}")
        print(f"account chip     : {app.dp_account_name.cget('text')!r}")
        print(f"account meta     : {app.dp_account_meta.cget('text')!r}")
        print(f"counts           : {app.dp_counts.cget('text')!r}")
        print(f"selected guild   : {app._dp_guild_name(app._dp_guild_id)!r}")
        print(f"action           : {app.dp_action.cget('text')!r} "
              f"state={app.dp_action.cget('state')!r}")
        print(f"ticked bots      : {app._dp_selected_keys()}")
        print(f"switches         : nuke_all={app.dp_nuke_all.get()} "
              f"auto={app.dp_auto.get()} dry={app.dp_dry.get()}")

        print("--- log ---")
        print(app.dp_log_box.get("1.0", "end").strip()[-2200:])

        print("--- panel block ---")
        cfg = json.loads(Path(app.active_config_path).read_text(encoding="utf-8"))
        print(json.dumps(cfg.get("panel"), indent=2))
        print(f"speed_preset kept    : {cfg.get('speed_preset')!r}")
        print(f"application_id kept  : {bool((cfg.get('bots') or [{}])[0].get('application_id'))}")

    def tick() -> None:
        if state["phase"] == "load":
            if app._dp_loading:
                state["waited"] += 0.2
                if state["waited"] > 45:
                    print("!! hydrate never finished")
                    app.destroy()
                    return
                app.after(200, tick)
                return
            app.tabs.set("Deploy")
            app.after(300, tick)
            state["phase"] = "select"
            return

        if state["phase"] == "select":
            target = pick_target()
            state["target"] = target
            if target:
                app._dp_select_guild(target)
            app.after(300, tick)
            state["phase"] = "dry"
            return

        if state["phase"] == "dry":
            app.dp_dry.select()
            app._dp_run_action()
            app.after(400, tick)
            state["phase"] = "fake-miss" if args.grant else "report"
            return

        if state["phase"] == "fake-miss":
            # Pretend one bot is absent so the grant path has work to do.
            gid = state["target"]
            bots = app._dp_state.get("bots") or {}
            for key, record in bots.items():
                if record.get("ok") and gid in (record.get("guild_ids") or set()):
                    record["guild_ids"] = set(record["guild_ids"]) - {gid}
                    state["bot"] = key
                    break
            app._dp_render_servers()
            app._dp_update_action()
            print(f"forced missing   : {state['bot']} on {gid} "
                  f"→ action={app.dp_action.cget('text')!r}")
            app.dp_dry.deselect()
            state["waited"] = 0.0
            app._dp_run_action()
            app.after(300, tick)
            state["phase"] = "granting"
            return

        if state["phase"] == "granting":
            if app._dp_busy and state["waited"] < 90:
                state["waited"] += 0.3
                app.after(300, tick)
                return
            record = (app._dp_state.get("bots") or {}).get(state["bot"]) or {}
            back = state["target"] in (record.get("guild_ids") or set())
            print(f"grant finished   : busy={app._dp_busy} after {state['waited']:.1f}s "
                  f"| {state['bot']} restored={back}")
            state["phase"] = "switch"
            app.after(300, tick)
            return

        if state["phase"] == "switch":
            # Two accounts, two repaints: the instant-switch contract.
            accounts = app._dp_state.get("accounts") or {}
            token = next(iter(accounts), "")
            if token:
                clone = dict(accounts[token])
                clone["label"] = str(clone.get("label", "account")) + "·copy"
                app._dp_state["accounts"]["copy-token"] = clone
                app._dp_select_account("copy-token")   # cold: builds this list once
                app._dp_select_account(token)          # warm: pack only
                rows_a = len(app._dp_rows)
                started = time.perf_counter()
                app._dp_select_account("copy-token")   # warm: pack only
                spent = (time.perf_counter() - started) * 1000
                app._dp_select_account(token)
                app._dp_state["accounts"].pop("copy-token", None)
                print(f"switch test      : rows={rows_a} · warm switch {spent:.1f}ms")
            state["phase"] = "report"
            app.after(300, tick)
            return

        if state["phase"] == "nuke":
            if state["fired"]:
                # The report phase loops back through `tick`; without this the
                # button fires again every cycle and the child is respawned
                # forever. One press is the contract under test.
                state["phase"] = "report"
                app.after(300, tick)
                return
            state["fired"] = True
            # Drive the real NUKE button, but with the form bounded so the run
            # is a 60-channel four-phase pass instead of the full twelve-phase
            # 250-channel sweep. The child still reads a config file the same
            # way it does in production.
            from tkinter import messagebox

            live = Path(app.active_config_path)
            target = Path(args.nuke).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            bounded = json.loads(live.read_text(encoding="utf-8"))
            target.write_text(json.dumps(bounded, indent=2), encoding="utf-8")
            app.active_config_path = str(target)
            app.config = bounded

            for widget, value in (
                (app.omega_channels, "60"),
                (app.omega_msgs, "5"),
                (app.omega_wh, "0"),
                (app.omega_threads, "0"),
            ):
                widget.delete(0, "end")
                widget.insert(0, value)
            keep = {"rebrand", "purge", "create", "flood"}
            for phase, var in app.omega_vars.items():
                if phase in ("ban_members", "mass_dm", "god_role", "autonuke", "leave_after"):
                    var.set(False)
                else:
                    var.set(phase in keep)

            gid = state["target"]
            if gid and gid != app._dp_guild_id:
                app._dp_select_guild(gid)
            for key, var in app._dp_bot_vars.items():
                var.set(key == "b1")
            app.dp_nuke_all.deselect()
            app._save_config(quiet=True)
            messagebox.askyesno = lambda *a, **k: True

            script = os.path.join(gui.TOOLS_DIR, "nuke_fleet.py")
            argv, _env = app._dp_nuke_cmd(script, gid, ["b1"])
            print(f"nuke target      : {app._dp_guild_name(gid)} ({gid})")
            print("nuke argv        : " + " ".join(argv[1:]))
            app._dp_nuke()
            state["waited"] = 0.0
            state["phase"] = "nuking"
            app.after(300, tick)
            return

        if state["phase"] == "nuking":
            running = app._dp_proc is not None and app._dp_proc.poll() is None
            if running and state["waited"] < 90:
                state["waited"] += 0.5
                if abs(state["waited"] % 5.0) < 0.001:
                    tail = app.dp_log_box.get("1.0", "end").strip().splitlines()[-3:]
                    print(f"  [{state['waited']:.0f}s pid={app._dp_proc.pid}] " + " | ".join(tail))
                app.after(500, tick)
                return
            print(f"nuke finished    : running={running} after {state['waited']:.1f}s")
            print(f"nuke button      : {app.dp_nuke_btn.cget('text')!r} "
                  f"state={app.dp_nuke_btn.cget('state')!r}")
            print(f"nuke meter       : {app.dp_rate.cget('text')!r}")
            state["phase"] = "report"
            app.after(400, tick)
            return

        if state["phase"] == "auto":
            if state["fired"]:
                state["phase"] = "report"
                app.after(300, tick)
                return
            state["fired"] = True
            from tkinter import messagebox

            live = Path(app.active_config_path)
            target = Path(args.auto).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            bounded = json.loads(live.read_text(encoding="utf-8"))
            bounded.setdefault("omega", {}).update(
                {"channels": 10, "messages_per_channel": 2, "webhooks": 0}
            )
            target.write_text(json.dumps(bounded, indent=2), encoding="utf-8")
            app.active_config_path = str(target)
            app.config = bounded

            gid = state["target"]
            if gid and gid != app._dp_guild_id:
                app._dp_select_guild(gid)
            for key, var in app._dp_bot_vars.items():
                var.set(key == "b1")
            app.dp_nuke_all.deselect()
            app.dp_auto.select()
            app._dp_save_panel()
            messagebox.askyesno = lambda *a, **k: True

            argv, _env = app._dp_auto_cmd(["b1"], gid)
            print(f"auto target      : {app._dp_guild_name(gid)} ({gid})")
            print("auto argv        : " + " ".join(argv[1:]))
            app._dp_nuke()
            print(f"auto button      : {app.dp_nuke_btn.cget('text')!r} "
                  f"state={app.dp_nuke_btn.cget('state')!r}")
            state["waited"] = 0.0
            state["phase"] = "auto-run"
            app.after(300, tick)
            return

        if state["phase"] == "auto-run":
            running = app._dp_proc is not None and app._dp_proc.poll() is None
            text = app.dp_log_box.get("1.0", "end")
            done = "cycle 1 ok" in text or "cycle 1 NOT OK" in text
            if running and not done and state["waited"] < 300:
                state["waited"] += 0.5
                if abs(state["waited"] % 10.0) < 0.001:
                    tail = text.strip().splitlines()[-2:]
                    print(f"  [auto {state['waited']:.0f}s] " + " | ".join(tail))
                app.after(500, tick)
                return
            print(f"auto cycle       : running={running} after {state['waited']:.1f}s")
            print(f"auto meter       : {app.dp_rate.cget('text')!r}")
            if running:
                # The brake is part of the contract: an autonomous loop with no
                # stop is a runaway. Prove the same button kills the tree.
                app._dp_stop()
                state["waited"] = 0.0
                state["phase"] = "auto-stop"
                app.after(300, tick)
                return
            state["phase"] = "report"
            app.after(400, tick)
            return

        if state["phase"] == "auto-stop":
            running = app._dp_proc is not None and app._dp_proc.poll() is None
            if running and state["waited"] < 20:
                state["waited"] += 0.5
                app.after(500, tick)
                return
            print(f"auto stop        : running={running} after {state['waited']:.1f}s")
            state["phase"] = "report"
            app.after(400, tick)
            return

        report()
        if args.auto and not state["fired"]:
            state["phase"] = "auto"
            app.after(300, tick)
            return
        if args.nuke and not state["fired"]:
            state["phase"] = "nuke"
            app.after(300, tick)
            return
        if args.hold > 0:
            app.after(int(args.hold * 1000), app.destroy)
            return
        app.destroy()

    app.after(900, tick)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
