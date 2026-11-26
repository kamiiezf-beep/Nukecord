"""The control API's write paths, driven offline.

    python tools/selftest_api.py

Every route here is called directly with a fake request, so no socket is opened
and no child process is spawned: `app.spawn` is replaced with a stub that records
the argv it was handed. The config lives in a temp directory, and NUKECORD_DATA
points there too so the supervisor cannot touch the repo's real state file.

The point of the suite is the agreement between three surfaces that used to
disagree: the settings route (no upper bound at all), the spec builder (clamped
to 500/100) and the engine itself (functions/omega.py `_int`, 250/1/500 etc.).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="nuke-api-"))
CFG = TMP / "config.json"

BOTS = [{"name": f"bot{index}", "token": f"token-{index}", "application_id": str(900 + index)}
        for index in range(1, 5)]


def write_cfg(omega: dict) -> None:
    CFG.write_text(
        json.dumps({"bots": BOTS, "omega": omega, "panel": {"selected": ["b1", "b2"]}}, indent=2),
        encoding="utf-8",
    )


# Junk on purpose: every field is out of range or the wrong type.
write_cfg({"channels": 900, "messages_per_channel": 0, "channel_concurrency": "x",
           "phases": ["flood", "nope", "BAN"]})

os.environ["CONFIG_PATH"] = str(CFG)
os.environ["NUKECORD_DATA"] = str(TMP)
sys.path.insert(0, str(ROOT / "web" / "server"))
sys.path.insert(0, str(ROOT / "tools"))

import app as A  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


def on_disk() -> dict:
    return json.loads(CFG.read_text(encoding="utf-8"))


class Req:
    """Just enough of aiohttp's Request for these handlers."""

    def __init__(self, body=None, query=None):
        self._body = body or {}
        self.query = query or {}

    async def json(self):
        return self._body

    @property
    def can_read_body(self):
        return bool(self._body)


def call(handler, body=None, query=None):
    """Returns (status, payload). Mirrors what the browser would see."""
    res = asyncio.run(handler(Req(body, query)))
    return res.status, json.loads(res.text)


print("=== clamp_count ===")
check("channels above the cap pins to 500", A.clamp_count("channels", 900) == 500, str(A.clamp_count("channels", 900)))
check("channels below the floor pins to 1", A.clamp_count("channels", 0) == 1)
check("a numeric string parses", A.clamp_count("channels", "12") == 12)
check("junk is None, not a default", A.clamp_count("channels", "lots") is None)
check("None is None", A.clamp_count("channels", None) is None)
check("messages cap is 100", A.clamp_count("messages_per_channel", 999) == 100)
check("concurrency cap is 40 (omega's)", A.clamp_count("channel_concurrency", 41) == 40)
check("concurrency floor is 1", A.clamp_count("channel_concurrency", -3) == 1)

print("=== clamp_or ===")
check("first usable candidate wins", A.clamp_or("channels", None, "x", 300) == 300, str(A.clamp_or("channels", None, "x", 300)))
check("falls through to the engine default", A.clamp_or("channels", None, "x") == 250)
check("no candidates is the default", A.clamp_or("channel_concurrency") == 16)

print("=== clamp_interval ===")
check("floor is 5s", A.clamp_interval(0) == 5.0, str(A.clamp_interval(0)))
check("cap is one hour", A.clamp_interval(99999) == 3600.0)
check("junk falls back to 120", A.clamp_interval("bad") == 120.0)
check("None falls back to 120", A.clamp_interval(None) == 120.0)
check("a real value survives", A.clamp_interval("240") == 240.0)

print("=== clean_phases ===")
check("unknown names are dropped, order is the engine's",
      A.clean_phases(["ban", "nope", "FLOOD"]) == ["flood", "ban"],
      str(A.clean_phases(["ban", "nope", "FLOOD"])))
check("case and whitespace are ignored", A.clean_phases([" FLOOD "]) == ["flood"])
check("duplicates collapse", A.clean_phases(["flood", "flood"]) == ["flood"])
check("a non-list is empty", A.clean_phases("flood") == [])
check("blank entries are empty", A.clean_phases(["", "  "]) == [])
check("the full list round-trips in order", A.clean_phases(list(A.OMEGA_PHASES)) == list(A.OMEGA_PHASES))

print("=== resolve_bots ===")
known, unknown = A.resolve_bots(["b1", "b9", "b1"])
check("known keys survive, order kept, duplicates gone", known == ["b1"], str(known))
check("unknown keys are reported", unknown == ["b9"], str(unknown))
check("nothing asked is nothing found", A.resolve_bots(None) == ([], []))
check("every key is positional so b4 resolves", A.resolve_bots(["b4"])[0] == ["b4"])

print("=== build_state reports what the engine runs ===")
A.STATE["data"] = {"accounts": {}, "bots": {}}
state = A.build_state(A.STATE["data"])
check("stored 900 reads as 500", state["omega"]["channels"] == 500, str(state["omega"]["channels"]))
check("stored 0 reads as 1", state["omega"]["messages_per_channel"] == 1, str(state["omega"]["messages_per_channel"]))
check("unreadable concurrency reads as the default", state["omega"]["channel_concurrency"] == 16, str(state["omega"]["channel_concurrency"]))
check("junk phases read as the valid ones", state["omega"]["phases"] == ["flood", "ban"], str(state["omega"]["phases"]))

print("=== POST /api/settings clamps and echoes ===")
write_cfg({"channels": 20, "messages_per_channel": 3, "channel_concurrency": 8})
status, payload = call(A.api_settings, {"channels": 9000, "messages_per_channel": -5, "channel_concurrency": 999})
check("200", status == 200, str(status))
check("echo pins channels to 500", payload["omega"]["channels"] == 500, str(payload))
check("echo pins messages to 1", payload["omega"]["messages_per_channel"] == 1)
check("echo pins concurrency to 40", payload["omega"]["channel_concurrency"] == 40)
saved = on_disk()["omega"]
check("disk agrees with the echo",
      (saved["channels"], saved["messages_per_channel"], saved["channel_concurrency"]) == (500, 1, 40),
      str(saved))

print("=== POST /api/settings leaves the file alone on junk ===")
status, payload = call(A.api_settings, {"channels": "abc", "messages_per_channel": None})
check("200", status == 200)
check("nothing echoed", payload["omega"] == {}, str(payload))
check("disk still holds the last good value", on_disk()["omega"]["channels"] == 500)

print("=== POST /api/settings phases ===")
status, payload = call(A.api_settings, {"phases": ["flood", "nonsense", "God"]})
check("200", status == 200)
check("only real phases stored", on_disk()["omega"]["phases"] == ["flood", "god"], str(on_disk()["omega"]["phases"]))
check("echo repeats them", payload["omega"]["phases"] == ["flood", "god"])
status, _ = call(A.api_settings, {"phases": "flood"})
check("a non-list is ignored", on_disk()["omega"]["phases"] == ["flood", "god"])

print("=== POST /api/nuke refuses a roster that has none of the keys ===")
status, payload = call(A.api_nuke, {"bots": ["b9", "b10"], "guild": "1"})
check("400", status == 400, str(status))
check("error names the keys", "b9" in payload["error"] and "b10" in payload["error"], payload.get("error", ""))
check("error names the roster", "b1" in payload["error"], payload.get("error", ""))

print("=== POST /api/nuke drops the stale key and keeps the good one ===")
calls: list[dict] = []


async def fake_spawn(argv, kind, env_extra=None):
    calls.append({"argv": argv, "kind": kind, "env": env_extra})
    return {"ok": True, "pid": 4242}


real_spawn = A.spawn
A.spawn = fake_spawn
try:
    status, payload = call(A.api_nuke, {"bots": ["b1", "b9"], "guild": "1", "dry_run": True})
    check("200", status == 200, str(status))
    check("spawned once", len(calls) == 1)
    argv = calls[0]["argv"] if calls else []
    check("argv carries only the live key", argv[argv.index("--bots") + 1] == "b1", str(argv))
    check("dry run is passed through", "--dry-run" in argv)
    check("the dropped key is reported", payload.get("skipped") == ["b9"], str(payload))

    print("=== start_autopilot filters the same way ===")
    calls.clear()
    result = asyncio.run(A.start_autopilot({"bots": ["b2", "b9"], "guild": "1", "channels": 9000,
                                            "messages": 500, "interval": 1, "cycles": 2}))
    check("it spawns", result.get("ok") is True, str(result))
    argv = calls[0]["argv"] if calls else []
    check("channels clamped in argv", argv[argv.index("--channels") + 1] == "500", str(argv))
    check("messages clamped in argv", argv[argv.index("--messages") + 1] == "100", str(argv))
    check("interval floored at 5s", argv[argv.index("--interval") + 1] == "5.0", str(argv))
    written = json.loads((A.TEMP / "web_autopilot_cfg.json").read_text(encoding="utf-8"))
    check("only the live bot is written to the filtered config",
          [bot["token"] for bot in written["bots"]] == ["token-2"], str(written.get("bots")))

    calls.clear()
    result = asyncio.run(A.start_autopilot({"bots": ["b9"], "guild": "1"}))
    check("an all-stale selection is refused", result.get("ok") is False and "b9" in result.get("error", ""), str(result))
    check("nothing spawned", calls == [])
finally:
    A.spawn = real_spawn

print("=== POST /api/supervisor arm refuses a stale key before arming ===")
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b9"], "guild": "1"}})
check("400", status == 400, str(status))
check("error names the key", "b9" in payload.get("error", ""), payload.get("error", ""))
check("supervisor stayed disarmed", A.supervisor().state["enabled"] is False)

print("=== spec_from clamps what the supervisor will run ===")
spec = A.spec_from({"bots": ["b1", "b2"], "guild": "1", "channels": 9000, "messages": 500, "interval": 0})
check("channels clamped", spec["channels"] == 500, str(spec["channels"]))
check("messages clamped", spec["messages"] == 100, str(spec["messages"]))
check("interval floored", spec["interval"] == 5.0, str(spec["interval"]))
check("bot count matches the live keys", spec["bot_count"] == 2, str(spec["bot_count"]))
spec = A.spec_from({"bots": ["b9"], "guild": "1"})
check("stale keys are dropped at arm time", spec["bots"] == [], str(spec["bots"]))

print("=== POST /api/spec uses the same bounds as the sliders ===")
status, payload = call(A.api_spec, {"text": "nuke 9000 channels 400 messages every 1 seconds"})
check("200", status == 200, str(status))
check("channels clamped from the sentence", payload["spec"]["channels"] == 500, str(payload["spec"]["channels"]))
check("messages clamped from the sentence", payload["spec"]["messages"] == 100, str(payload["spec"]["messages"]))
check("interval floored from the sentence", payload["spec"]["interval"] == 5.0, str(payload["spec"]["interval"]))
status, payload = call(A.api_spec, {"text": "nuke everything"})
check("a preset word still outranks the live config", payload["spec"]["preset"] == "push", str(payload["spec"]["preset"]))
check("the preset's own numbers are not clamped away", (payload["spec"]["channels"], payload["spec"]["messages"]) == (400, 20),
      str((payload["spec"]["channels"], payload["spec"]["messages"])))
check("phases come from the cleaned config", payload["spec"]["phases"] == ["flood", "god"], str(payload["spec"]["phases"]))

print("=== POST /api/panel still prunes against the roster ===")
status, payload = call(A.api_panel, {"selected": ["b1", "b9"]})
check("200", status == 200)
check("stale key refused on the way in", payload["panel"]["selected"] == ["b1"], str(payload["panel"]["selected"]))

print("=== POST /api/panel remembers the speed preset ===")
status, payload = call(A.api_panel, {"preset": "safe"})
check("200", status == 200)
check("the preset is echoed", payload["panel"]["preset"] == "safe", str(payload["panel"].get("preset")))
check("the preset reached the file", on_disk()["panel"]["preset"] == "safe", str(on_disk()["panel"]))
check("it survives a re-read", A.deploy.read_panel(CFG)["preset"] == "safe")

print("=== POST /api/panel refuses a field of the wrong type ===")
status, payload = call(A.api_panel, {"selected": "b1,b2", "dry_run": "yes", "last_guild": 42})
check("200", status == 200)
check("a string is not a selection", payload["panel"]["selected"] == ["b1"], str(payload["panel"]["selected"]))
check("a string is not a bool", payload["panel"]["dry_run"] is False, str(payload["panel"]["dry_run"]))
check("a number is not a guild id", payload["panel"]["last_guild"] == "", str(payload["panel"]["last_guild"]))
check("disk agrees", on_disk()["panel"]["selected"] == ["b1"])

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
