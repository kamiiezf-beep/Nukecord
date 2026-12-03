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


def write_cfg(omega: dict, **extra) -> None:
    payload = {"bots": BOTS, "omega": omega, "panel": {"selected": ["b1", "b2"]}}
    payload.update(extra)
    CFG.write_text(json.dumps(payload, indent=2), encoding="utf-8")


# Junk on purpose: every field is out of range or the wrong type.
write_cfg({"channels": 900, "messages_per_channel": 0, "channel_concurrency": "x",
           "phases": ["flood", "nope", "BAN"]})

os.environ["CONFIG_PATH"] = str(CFG)
os.environ["NUKECORD_DATA"] = str(TMP)
sys.path.insert(0, str(ROOT / "web" / "server"))
sys.path.insert(0, str(ROOT / "tools"))

import app as A  # noqa: E402
import settings as S  # noqa: E402
from aiohttp import ContentTypeError, web  # noqa: E402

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

    def __init__(self, body=None, query=None, method="POST", raw=None):
        self._body = body or {}
        self.query = query or {}
        self.method = method
        self._raw = raw if raw is not None else b""
        # aiohttp's payload state turns can_read_body False once the guard has
        # read it; the header is what request_body() checks instead.
        self.content_length = 1
        self.headers = {}

    async def json(self):
        return self._body

    async def read(self):
        return self._raw

    @property
    def can_read_body(self):
        return bool(self._body)


def call(handler, body=None, query=None, method="POST", raw=None):
    """Returns (status, payload). Mirrors what the browser would see."""
    res = asyncio.run(handler(Req(body, query, method, raw)))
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

print("=== the build number ===")
status, payload = call(A.api_health, method="GET")
check("health answers", status == 200, str(status))
check("health carries an app version", bool(payload.get("app_version")), str(payload))
check("the version looks like one", A._VERSION_OK.match(payload.get("app_version") or "") is not None,
      payload.get("app_version", ""))
check("it is the version this tree is stamped with", payload.get("app_version") == A._app_version(),
      f"{payload.get('app_version')} vs {A._app_version()}")


async def _empty_hydrate(force=False):
    return {}


_real_hydrate = A.hydrate
A.hydrate = _empty_hydrate
try:
    status, payload = call(A.api_state, method="GET")
finally:
    A.hydrate = _real_hydrate
check("state answers", status == 200, str(status))
check("state carries the same version", payload.get("app_version") == A.APP_VERSION,
      str(payload.get("app_version")))

print("=== a junk guild row cannot 500 /api/state ===")
# The rows are built from a remote body: a member count that arrived as a word
# was `TypeError: bad operand type for unary -` inside the sort, and a name that
# arrived as a number was an AttributeError on `.lower()`. Either one blanked the
# whole panel at boot.
junk_rows = A._guild_rows({
    "accounts": {"t": {"manageable": [
        {"id": "1", "name": "Alpha", "approximate_member_count": "many"},
        {"id": "2", "name": 42, "approximate_member_count": 5},
        {"id": "3", "name": None, "approximate_member_count": 1e400},
        {"id": "4", "name": "Beta", "approximate_member_count": 7},
    ]}},
    "bots": {},
})
check("every row survives", len(junk_rows) == 4, str(junk_rows))
check("a word for a member count reads as zero",
      next(r for r in junk_rows if r["id"] == "1")["members"] == 0, str(junk_rows))
check("a numeric name is a string",
      next(r for r in junk_rows if r["id"] == "2")["name"] == "42", str(junk_rows))
check("a missing name falls back to the id",
      next(r for r in junk_rows if r["id"] == "3")["name"] == "3", str(junk_rows))
check("an infinite member count reads as zero",
      next(r for r in junk_rows if r["id"] == "3")["members"] == 0, str(junk_rows))
check("the real counts still sort first",
      [r["id"] for r in junk_rows][:2] == ["4", "2"], str([r["id"] for r in junk_rows]))

# The shell hands the number over in NUKECORD_VERSION because a packaged server
# cannot read package.json from inside the asar. Junk in that variable must fall
# back to the file, not print garbage in the top bar.
saved_env = os.environ.get("NUKECORD_VERSION")
try:
    os.environ["NUKECORD_VERSION"] = "1.2.3-rc1"
    check("the shell's version wins", A._app_version() == "1.2.3-rc1", A._app_version())
    os.environ["NUKECORD_VERSION"] = "latest"
    check("junk falls back to package.json",
          A._VERSION_OK.match(A._app_version()) is not None, A._app_version())
    os.environ["NUKECORD_VERSION"] = ""
    check("an empty value falls back too",
          A._VERSION_OK.match(A._app_version()) is not None, A._app_version())
finally:
    if saved_env is None:
        os.environ.pop("NUKECORD_VERSION", None)
    else:
        os.environ["NUKECORD_VERSION"] = saved_env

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

BASE_OMEGA = {"channels": 500, "messages_per_channel": 1, "channel_concurrency": 40, "phases": ["flood", "god"]}
print("=== speed preset contract ===")
# A preset is one meaning in two places: the budget omega runs and the pacing
# the modules read. If a preset is missing a knob the modules ask for, the
# module silently falls back to its own default and the panel lies about speed.
PRESET_KEYS = [
    "semaphore", "batch_delay", "guild_spacing", "delete_delay", "ban_delay",
    "rebrand_delay", "chunk_size", "delay_min", "delay_max",
    "nuke_concurrency", "flood_concurrency", "purge_concurrency",
    "webhook_concurrency", "chaos_concurrency", "super_concurrency",
    "super_flood_concurrency", "loop_concurrency", "guild_concurrency",
    "create_concurrency", "create_delay",
    "cycle_sleep", "lockdown_sleep", "webhook_burst",
]
check("three presets exist", sorted(S.SPEED_PRESETS) == ["fast", "max", "normal"], str(sorted(S.SPEED_PRESETS)))
for name, preset in S.SPEED_PRESETS.items():
    missing = [key for key in PRESET_KEYS if key not in preset]
    check(f"{name} carries every knob", not missing, f"missing {missing}")
check("normal is the slowest fan-out",
      S.SPEED_PRESETS["normal"]["nuke_concurrency"] < S.SPEED_PRESETS["fast"]["nuke_concurrency"]
      < S.SPEED_PRESETS["max"]["nuke_concurrency"])
check("normal waits longer between cycles",
      S.SPEED_PRESETS["normal"]["cycle_sleep"] > S.SPEED_PRESETS["fast"]["cycle_sleep"]
      > S.SPEED_PRESETS["max"]["cycle_sleep"])

write_cfg(BASE_OMEGA)
check("no speed_preset in the file means fast", S.get_speed_preset() is S.SPEED_PRESETS["fast"])
write_cfg(BASE_OMEGA, speed_preset="MAX")
check("case does not matter", S.get_speed_preset() is S.SPEED_PRESETS["max"])
write_cfg(BASE_OMEGA, speed_preset="turbo")
check("junk falls back to fast, not to a crash", S.get_speed_preset() is S.SPEED_PRESETS["fast"])

write_cfg(BASE_OMEGA, speed_preset="max")
check("knob reads the active preset", S.speed_knob("nuke_concurrency", 999) == S.SPEED_PRESETS["max"]["nuke_concurrency"])
check("knob floors at 1", S.speed_knob("nuke_concurrency", 0) >= 1)
check("knob survives a junk value",
      S.speed_knob("nuke_concurrency", 7) >= 1)
check("float reads the active preset", S.speed_float("cycle_sleep", 99.0) == S.SPEED_PRESETS["max"]["cycle_sleep"])
check("float never goes negative", S.speed_float("cycle_sleep", -4.0) >= 0.0)

print("=== POST /api/settings drives the preset ===")
write_cfg(BASE_OMEGA, speed_preset="fast")
status, payload = call(A.api_settings, {"speed_preset": "normal"})
check("200", status == 200, str(status))
check("echo repeats it", payload["omega"].get("speed_preset") == "normal", str(payload))
check("disk holds it", on_disk().get("speed_preset") == "normal", str(on_disk().get("speed_preset")))
check("the engine now reads normal", S.get_speed_preset() is S.SPEED_PRESETS["normal"])

status, payload = call(A.api_settings, {"speed_preset": "turbo"})
check("junk preset is ignored, not written", "speed_preset" not in payload["omega"], str(payload))
check("disk keeps the last good one", on_disk().get("speed_preset") == "normal")

status, payload = call(A.api_settings, {"speed_preset": 7})
check("a number is not a preset", "speed_preset" not in payload["omega"] and on_disk().get("speed_preset") == "normal")

print("=== a config whose omega is not an object still saves ===")
# A hand-edited config holding "omega": "fast" parsed fine and then raised
# `'str' object does not support item assignment` inside the save — a 500 from
# a file the panel had already read. read_cfg() repairs the shape at the door.
CFG.write_text(json.dumps({"bots": BOTS, "omega": "fast", "panel": {"selected": ["b1"]}}),
               encoding="utf-8")
status, payload = call(A.api_settings, {"channels": 7})
check("200 from a string omega", status == 200, f"{status} {payload}")
check("the save wrote a real omega block", on_disk()["omega"]["channels"] == 7,
      str(on_disk().get("omega")))
check("read_cfg repairs the shape", A.read_cfg()["omega"]["channels"] == 7,
      str(A.read_cfg().get("omega")))
CFG.write_text(json.dumps({"bots": "nope", "omega": {}, "panel": {}}), encoding="utf-8")
check("a string where the fleet belongs reads as no bots", A.read_cfg()["bots"] == [],
      str(A.read_cfg().get("bots")))

write_cfg(BASE_OMEGA, speed_preset="turbo")
A.STATE["data"] = {"accounts": {}, "bots": {}}
check("state reports fast for a junk stored value",
      A.build_state(A.STATE["data"])["omega"]["speed_preset"] == "fast")
write_cfg(BASE_OMEGA, speed_preset="max")
check("state reports the real preset",
      A.build_state(A.STATE["data"])["omega"]["speed_preset"] == "max")

print("=== POST /api/nuke refuses a roster that has none of the keys ===")
status, payload = call(A.api_nuke, {"bots": ["b9", "b10"], "guild": "123456789012345678"})
check("400", status == 400, str(status))
check("error names the keys", "b9" in payload["error"] and "b10" in payload["error"], payload.get("error", ""))
check("error names the roster", "b1" in payload["error"], payload.get("error", ""))

print("=== POST /api/nuke drops the stale key and keeps the good one ===")
status, payload = call(A.api_nuke, {"bots": "b1", "guild": "123456789012345678"})
check("a bots value that is not a list is a 400", status == 400, str(status))
check("the error names the list", payload.get("error") == "bots must be a list", payload.get("error", ""))
status, payload = call(A.api_nuke, {"bots": ["b1"], "all": "false"})
check("a string all flag is a 400, not a nuke-all", status == 400, str(status))
check("the error names the flag", payload.get("error") == "all must be true or false", payload.get("error", ""))

calls: list[dict] = []


async def fake_spawn(argv, kind, env_extra=None):
    calls.append({"argv": argv, "kind": kind, "env": env_extra})
    return {"ok": True, "pid": 4242}


real_spawn = A.spawn
A.spawn = fake_spawn
try:
    status, payload = call(A.api_nuke, {"bots": ["b1", "b9"], "guild": "123456789012345678", "dry_run": True})
    check("200", status == 200, str(status))
    check("spawned once", len(calls) == 1)
    argv = calls[0]["argv"] if calls else []
    check("argv carries only the live key", argv[argv.index("--bots") + 1] == "b1", str(argv))
    check("dry run is passed through", "--dry-run" in argv)
    check("the dropped key is reported", payload.get("skipped") == ["b9"], str(payload))

    # "false" is a truthy string: a nuke marked dry that then deletes is the
    # worst reading of a flag, so anything that is not a real boolean is refused
    # before the child exists.
    for junk in ("false", "yes", 1, 0, [], {}, None):
        calls.clear()
        status, payload = call(A.api_nuke, {
            "bots": ["b1"], "guild": "123456789012345678", "dry_run": junk})
        check(f"dry_run {junk!r} is a 400", status == 400, str(status))
        check(f"dry_run {junk!r} names the flag",
              payload.get("error") == "dry_run must be true or false", payload.get("error", ""))
        check(f"dry_run {junk!r} spawns nothing", not calls, str(calls))

    calls.clear()
    status, payload = call(A.api_nuke, {
        "bots": ["b1"], "guild": "123456789012345678", "dry_run": False})
    check("an explicit false still runs", status == 200, str(status))
    check("and the live argv has no dry flag",
          "--dry-run" not in (calls[0]["argv"] if calls else []), str(calls))

    print("=== start_autopilot filters the same way ===")
    calls.clear()
    result = asyncio.run(A.start_autopilot({"bots": ["b2", "b9"], "guild": "123456789012345678", "channels": 9000,
                                            "messages": 500, "interval": 1, "cycles": 2}))
    check("it spawns", result.get("ok") is True, str(result))
    argv = calls[0]["argv"] if calls else []
    check("channels clamped in argv", argv[argv.index("--channels") + 1] == "500", str(argv))
    check("messages clamped in argv", argv[argv.index("--messages") + 1] == "100", str(argv))
    check("interval floored at 5s", argv[argv.index("--interval") + 1] == "5.0", str(argv))
    filtered = A.state_home() / "run" / "autopilot_cfg.json"
    written = json.loads(filtered.read_text(encoding="utf-8"))
    check("only the live bot is written to the filtered config",
          [bot["token"] for bot in written["bots"]] == ["token-2"], str(written.get("bots")))
    # This copy holds every live token. It belongs beside the config, not in
    # the system temp folder that outlives an uninstall.
    check("the token copy is not in TEMP", A.TEMP not in filtered.parents, str(filtered))

    stale = A.TEMP / "web_autopilot_cfg.json"
    stale.write_text('{"token": "left-behind"}', encoding="utf-8")
    A.prune_temp_tokens()
    check("the token copy an older build left in TEMP is removed",
          not stale.exists(), str(stale))

    calls.clear()
    result = asyncio.run(A.start_autopilot({"bots": ["b9"], "guild": "123456789012345678"}))
    check("an all-stale selection is refused", result.get("ok") is False and "b9" in result.get("error", ""), str(result))
    check("nothing spawned", calls == [])
finally:
    A.spawn = real_spawn

print("=== POST /api/supervisor arm refuses a stale key before arming ===")
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b9"], "guild": "123456789012345678"}})
check("400", status == 400, str(status))
check("error names the key", "b9" in payload.get("error", ""), payload.get("error", ""))
check("supervisor stayed disarmed", A.supervisor().state["enabled"] is False)

print("=== POST /api/supervisor refuses the wrong shape instead of crashing ===")
# Every one of these used to be a 500: `.get` on an int spec, `int()` on a
# word, `resolve_bots` walking a number's digits. A typo is a 400.
status, payload = call(A.api_supervisor, {"action": "arm", "spec": 7})
check("a non-object spec is a 400", status == 400, str(status))
check("the reason names the spec", payload.get("error") == "spec must be an object", payload.get("error", ""))
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": 7, "guild": "123456789012345678"}})
check("a non-list bots is a 400", status == 400, str(status))
check("the reason names the list", payload.get("error") == "bots must be a list", payload.get("error", ""))
check("the supervisor stayed disarmed", A.supervisor().state["enabled"] is False)
status, payload = call(A.api_autopilot, {"action": "start", "bots": "b1", "guild": "123456789012345678"})
check("autopilot refuses a bots string before spawning", status == 400, str(status))
check("the reason names the list", payload.get("error") == "bots must be a list", payload.get("error", ""))
status, payload = call(A.api_autopilot, {"action": "start", "bots": ["b1"], "guild": "123456789012345678", "cycles": -3})
check("autopilot refuses a negative cycle count", status == 400, str(status))
check("the reason says zero or more", payload.get("error") == "cycles must be 0 or more",
      payload.get("error", ""))
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b1"], "all": "false"}})
check("a string all flag is a 400, not a fleet arm", status == 400, str(status))
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {
    "bots": ["b1"], "guild": "123456789012345678", "expect_icon": "false"}})
check("a string expect_icon is a 400", status == 400, str(status))
check("and the refusal names it", "expect_icon" in payload.get("error", ""), payload.get("error", ""))
check("nothing was armed for it", A.supervisor().state["enabled"] is False)
status, payload = call(A.api_supervisor, {"action": "target", "cycles": "x"})
check("a junk cycle target is a 400", status == 400, str(status))
check("the reason names the number", payload.get("error") == "cycles must be a number", payload.get("error", ""))
status, payload = call(A.api_supervisor, {"action": "target", "cycles": "3"})
check("a numeric string still sets the target",
      status == 200 and payload["supervisor"]["cycles_target"] == 3, str(payload.get("supervisor")))
status, payload = call(A.api_supervisor, {"action": "target", "cycles": -2})
check("a negative target is a 400, not forever", status == 400, str(status))
check("the reason says zero or more", payload.get("error") == "cycles must be 0 or more", payload.get("error", ""))
check("the stored target survived", A.supervisor().state["cycles_target"] == 3,
      str(A.supervisor().state.get("cycles_target")))

print("=== a number too big for an int is a 400, not a 500 ===")
# JSON has no size bound: Python parses "1e400" into inf, and int(inf) raises
# OverflowError, which is not a ValueError. All three routes answered
# "500 Server got itself in trouble" for a number a client can type.
INF = float("inf")
status, payload = call(A.api_supervisor, {"action": "target", "cycles": INF})
check("an infinite cycle target is a 400", status == 400, str(status))
check("the reason names the number", payload.get("error") == "cycles must be a number",
      payload.get("error", ""))
check("the target did not move", A.supervisor().state["cycles_target"] == 3,
      str(A.supervisor().state.get("cycles_target")))
status, payload = call(A.api_supervisor, {"action": "retries", "retries": INF})
check("an infinite retry budget is a 400", status == 400, str(status))
check("the budget did not move", A.supervisor().retries() != INF, str(A.supervisor().retries()))
status, payload = call(A.api_supervisor, {
    "action": "arm", "spec": {"bots": ["b1"], "guild": "123456789012345678", "cycles": INF}})
check("an infinite arm is a 400", status == 400, str(status))
check("the supervisor stayed disarmed", A.supervisor().state["enabled"] is False)
status, payload = call(A.api_autopilot, {
    "action": "start", "bots": ["b1"], "guild": "123456789012345678", "cycles": INF})
check("an infinite autopilot cycle count is a 400", status == 400, str(status))
status, payload = call(A.api_content, {"attach_every": INF})
check("an infinite attach_every is a 400", status == 400, str(status))
check("the error names the field", "attach_every" in payload.get("error", ""),
      payload.get("error", ""))
check("the stored attach_every did not take it", A.read_cfg().get("omega", {}).get("attach_every") != INF,
      str(A.read_cfg().get("omega", {}).get("attach_every")))
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b1"], "guild": "123456789012345678", "cycles": -1}})
check("arming with a negative cycle count is a 400", status == 400, str(status))
check("the arm refusal says zero or more", payload.get("error") == "cycles must be 0 or more",
      payload.get("error", ""))
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b1"], "guild": "123456789012345678", "cycles": "lots"}})
check("arming with junk cycles is a 400, not an endless run", status == 400, str(status))
check("the arm refusal names the number", payload.get("error") == "cycles must be a number",
      payload.get("error", ""))
check("a refused arm left the supervisor alone", A.supervisor().state["enabled"] is False,
      str(A.supervisor().state.get("enabled")))

print("=== the loop refuses a proxy pool that is not a pool ===")
# `[str(p) for p in egress or []]` raised TypeError on a number and silently
# armed a pool made of a dict's keys. Neither is a pool an operator meant.
for label, pool in (("a number", 5), ("a dict", {"host": 1}), ("a bool in the pool", [True]),
                    ("a blank entry", ["  "]), ("a nested list", [["http://x"]])):
    status, payload = call(A.api_supervisor, {"action": "arm", "spec": {
        "bots": ["b1"], "guild": "123456789012345678", "egress": pool}})
    check(f"{label} is a 400, not a 500", status == 400, f"{status} {payload}")
check("the arm refusal names egress", "egress" in (payload.get("error") or ""),
      str(payload.get("error")))
check("the refused pool left the supervisor disarmed",
      A.supervisor().state["enabled"] is False, str(A.supervisor().state.get("enabled")))
spec = A.spec_from({"bots": ["b1"], "guild": "1", "egress": ["http://127.0.0.1:8888"]})
check("a real pool survives", spec["egress"] == ["http://127.0.0.1:8888"], str(spec["egress"]))
check("no pool is an empty pool", A.spec_from({"bots": ["b1"], "guild": "1"}).get("egress") == [])

# The same regex the guild-settings card uses. An arm against "abc" used to be
# accepted, spawn a cycle, fail, retry — and pay for it again every interval.
print("=== the loop refuses a server id that is not an id ===")
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b1"], "guild": "abc"}})
check("arming a word is a 400", status == 400, str(status))
check("the arm refusal names the id",
      "not a discord id" in payload.get("error", ""), payload.get("error", ""))
check("the junk arm left the supervisor disarmed",
      A.supervisor().state["enabled"] is False, str(A.supervisor().state.get("enabled")))
status, payload = call(A.api_supervisor, {"action": "arm", "spec": {"bots": ["b1"], "guild": "9"}})
check("arming a short number is a 400", status == 400, str(status))
status, payload = call(A.api_autopilot, {"action": "start", "bots": ["b1"], "guild": "abc"})
check("the autopilot button refuses a junk id",
      payload.get("ok") is False
      and payload.get("error") == "that server id is not a discord id", str(payload))
check("nothing was left running after the junk start",
      A.RUN["proc"] is None, str(A.RUN["proc"]))

print("=== spec_from clamps what the supervisor will run ===")
spec = A.spec_from({"bots": ["b1", "b2"], "guild": "123456789012345678", "channels": 9000, "messages": 500, "interval": 0})
check("channels clamped", spec["channels"] == 500, str(spec["channels"]))
check("messages clamped", spec["messages"] == 100, str(spec["messages"]))
check("interval floored", spec["interval"] == 5.0, str(spec["interval"]))
check("bot count matches the live keys", spec["bot_count"] == 2, str(spec["bot_count"]))
spec = A.spec_from({"bots": ["b9"], "guild": "123456789012345678"})
check("stale keys are dropped at arm time", spec["bots"] == [], str(spec["bots"]))

print("=== the spec only expects branding the config can land ===")
# The live probe burned its whole retry budget on a guild with no icon: every
# cycle failed on "no guild icon", healed, failed the same way again. The spec
# has to ask what this config can produce, not what a healthy guild has.
real_functions = A.FUNCTIONS
empty_functions = TMP / "functions-empty"
empty_functions.mkdir(exist_ok=True)
A.FUNCTIONS = empty_functions
try:
    write_cfg({"channels": 10})
    spec = A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})
    check("no icon source means no icon expectation", spec["expect_icon"] is False,
          str(spec["expect_icon"]))
    check("no channel topic means no topic expectation", spec["expect_topics"] is False,
          str(spec["expect_topics"]))
    check("an explicit body value still wins",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "expect_icon": True})["expect_icon"] is True,
          "explicit expect_icon was overridden")

    icon_file = TMP / "icon.png"
    icon_file.write_bytes(b"\x89PNG\r\n\x1a\n")
    write_cfg({"channels": 10}, server_icon_path=str(icon_file))
    check("a configured icon file is expected",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})["expect_icon"] is True, "icon not expected")

    write_cfg({"channels": 10}, server_icon_path=str(TMP / "gone.png"))
    check("a path that is not a file is not an icon",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})["expect_icon"] is False, "missing file expected")

    write_cfg({"channels": 10}, server_icon_path=str(icon_file), keep_branding=True)
    check("keep_branding claims nothing about the icon",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})["expect_icon"] is False, "kept icon expected")

    write_cfg({"channels": 10}, channel_topic="nuke-{i}")
    check("a configured topic is expected",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})["expect_topics"] is True, "topic not expected")
    write_cfg({"channels": 10}, channel_topic="   ")
    check("a blank topic is not a topic",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})["expect_topics"] is False, "blank topic expected")

    (empty_functions / "nuke_bot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    write_cfg({"channels": 10})
    check("a bundled fallback icon counts",
          A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})["expect_icon"] is True, "bundled icon missed")

    write_cfg({"channels": 10}, channel_topic="nuke-{i}")
    built = A.build_spec("nuke 40 channels 3 messages")
    check("the command box mirrors the same defaults",
          (built["expect_icon"], built["expect_topics"]) == (True, True),
          str((built["expect_icon"], built["expect_topics"])))
    (empty_functions / "nuke_bot.png").unlink()
    write_cfg({"channels": 10})
    built = A.build_spec("nuke 40 channels 3 messages")
    check("a config with no icon source builds no icon claim", built["expect_icon"] is False,
          str(built["expect_icon"]))
finally:
    A.FUNCTIONS = real_functions
write_cfg(BASE_OMEGA, speed_preset="max")

print("=== a spec that predates the expect keys does not inherit them ===")


class _SpawnRecorder:
    def __init__(self):
        self.argv = None

    async def __call__(self, argv, kind, env_extra=None):
        self.argv = list(argv)
        return {"ok": True, "pid": 4242}


recorder = _SpawnRecorder()
saved_spawn = A.spawn
saved_child = A.child_alive
A.spawn = recorder
A.child_alive = lambda: False
try:
    write_cfg({"channels": 10})
    asyncio.run(A.start_autopilot({"bots": ["b1"], "guild": "123456789012345678", "cycles": 1}))
    check("an old spec gets no --expect-icon", "--expect-icon" not in (recorder.argv or []),
          str(recorder.argv))
    check("an old spec gets no --expect-topics", "--expect-topics" not in (recorder.argv or []),
          str(recorder.argv))
    write_cfg({"channels": 10}, channel_topic="nuke-{i}")
    asyncio.run(A.start_autopilot({"bots": ["b1"], "guild": "123456789012345678", "cycles": 1}))
    check("a configured topic still arms --expect-topics", "--expect-topics" in (recorder.argv or []),
          str(recorder.argv))
finally:
    A.spawn = saved_spawn
    A.child_alive = saved_child

print("=== arming again after a finished target starts a new count ===")
# Live: a finished 1-cycle run left cycles_ok=1, so remaining() answered 0 and
# the next arm spawned autopilot with --cycles 0, which means "until stopped".
sup = A.supervisor()
sup.arm(A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "cycles": 1}))
sup.state["cycles_ok"] = 1
sup.state["cycles_done"] = 1
sup.arm(A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "cycles": 1}))
check("the new arm owes a cycle", sup.remaining() == 1, str(sup.remaining()))
check("the new arm counts from zero", sup.state["cycles_ok"] == 0, str(sup.state["cycles_ok"]))
check("the new arm still spawns", sup.decide(now=A.time.time()) == "spawn", sup.decide(now=A.time.time()))
sup.disarm("test done")
write_cfg(BASE_OMEGA, speed_preset="max")

print("=== the retry budget is part of the spec ===")
spec = A.spec_from({"bots": ["b1"], "guild": "123456789012345678"})
check("no retries in the body means twenty", spec["retries"] == 20, str(spec["retries"]))
check("an explicit budget is kept", A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "retries": 7})["retries"] == 7,
      str(A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "retries": 7})["retries"]))
check("a negative budget floors at zero",
      A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "retries": -5})["retries"] == 0, "0")
check("an absurd budget caps",
      A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "retries": 10 ** 6})["retries"] == A.clamp_retries(10 ** 6),
      str(A.clamp_retries(10 ** 6)))
check("junk falls back to the default",
      A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "retries": "lots"})["retries"] == 20, "20")

print("=== POST /api/supervisor can move the budget while armed ===")
A.supervisor().arm(A.spec_from({"bots": ["b1"], "guild": "123456789012345678", "retries": 4}))
status, payload = call(A.api_supervisor, {"action": "retries", "retries": 9})
check("200", status == 200, str(status))
check("the snapshot carries the new budget", payload["supervisor"]["retries"] == 9,
      str(payload["supervisor"].get("retries")))
check("the spec carries it too", A.supervisor().state["spec"]["retries"] == 9,
      str(A.supervisor().state["spec"].get("retries")))
check("arming again did not reset the counters", payload["supervisor"]["enabled"] is True)
status, payload = call(A.api_supervisor, {"action": "retries", "retries": -1})
check("a negative budget floors at zero", payload["supervisor"]["retries"] == 0,
      str(payload["supervisor"].get("retries")))
status, payload = call(A.api_supervisor, {"action": "retries", "retries": "lots"})
check("a junk budget is a 400, not a silent reset", status == 400, str(status))
check("the reason names the field", payload.get("error") == "retries must be a number", payload.get("error", ""))
check("the stored budget survived the refusal", A.supervisor().retries() == 0, str(A.supervisor().retries()))
A.supervisor().disarm("test")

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
status, payload = call(A.api_spec, {"text": 7})
check("a non-string sentence is a 400", status == 400, str(status))
check("the reason names the text", payload.get("error") == "text must be a string", payload.get("error", ""))

print("=== the spec agrees with itself about how many bots run ===")
# An empty pick is not zero bots: the launcher falls back to every token in the
# roster. The spec used to floor the count at 1 while the summary counted 0, so
# the confirm modal and the line under it disagreed.
roster = A.deploy.bot_roster(A.read_cfg())
check("an empty pick falls back to the whole roster",
      A.effective_bot_count([]) == len(roster), f"{A.effective_bot_count([])} vs {len(roster)}")
check("a named pick is counted exactly",
      A.effective_bot_count(["b1", "b2"]) == 2, str(A.effective_bot_count(["b1", "b2"])))
status, payload = call(A.api_spec, {"text": "nuke everything"})
spec = payload["spec"]
check("bot_count matches the resolved bot list",
      spec["bot_count"] == len(spec["bots"]), f'{spec["bot_count"]} vs {len(spec["bots"])}')
check("per_cycle is bots x channels x messages",
      spec["per_cycle"] == spec["bot_count"] * spec["channels"] * spec["messages"],
      f'{spec["per_cycle"]} vs {spec["bot_count"] * spec["channels"] * spec["messages"]}')
check("the summary names the same bot count",
      f'{spec["bot_count"]} bot(s)' in spec["summary"], spec["summary"])
status, payload = call(A.api_spec, {"text": "nuke 40 channels 3 messages with b1 and b2"})
picked = payload["spec"]
check("a named pick is honoured exactly", picked["bots"] == ["b1", "b2"], str(picked["bots"]))
check("and the count follows the pick", picked["bot_count"] == 2, str(picked["bot_count"]))
check("and per_cycle follows the count", picked["per_cycle"] == 240, str(picked["per_cycle"]))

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

print("=== _json_object finds the report past a leading warning ===")
check("a bare object parses", A._json_object('{"ok": true}') == {"ok": True})
check("a warning line before it is skipped",
      A._json_object('warning: something\n{"a": 1}') == {"a": 1})
check("trailing noise is ignored", A._json_object('{"a": 1} then more') == {"a": 1})
check("no brace is empty", A._json_object("nope") == {})
check("broken JSON is empty, not an exception", A._json_object('{"a": ') == {})
check("a bare array is not an object", A._json_object("[1, 2]") == {})

print("=== verify_argv builds the read-back command ===")
argv = A.verify_argv("123", None, None)
check("the script is verify.py", any(part.endswith("verify.py") for part in argv), str(argv[:3]))
check("the config is passed explicitly", "--config" in argv)
check("the guild is passed", argv[argv.index("--guild") + 1] == "123")
check("json output is requested", "--json" in argv)
check("no expectation means no flag", "--expect-channels" not in argv)
argv = A.verify_argv("123", 9000, {"expect_name": "GETFUCKED", "expect_icon": True, "expect_topics": True})
check("the channel count is clamped like every other surface",
      argv[argv.index("--expect-channels") + 1] == "500",
      str(argv))
check("the name expectation rides along", argv[argv.index("--expect-name") + 1] == "GETFUCKED")
check("icon expectation is a flag", "--expect-icon" in argv)
check("topic expectation is a flag", "--expect-topics" in argv)

CANNED = {
    "guild": "123123123123123123", "bot": "bot1", "bot_key": "b1",
    "facts": {"id": "123", "name": "GETFUCKED", "channels": 250, "text_channels": 248,
              "roles": 8, "topics": 248, "icon": True, "description": "x"},
    "messages": {"sampled_messages": 40, "sampled_pings": 37},
    "problems": [], "ok": True,
}


async def _stub_child(argv, timeout):
    _stub_child.argv = argv
    _stub_child.snap = A.verify_snapshot()
    return 0, json.dumps(CANNED, indent=2)


async def _stub_timeout(argv, timeout):
    return 124, ""


async def _stub_garbage(argv, timeout):
    return 0, "Traceback (most recent call last):\n  ...\nRuntimeError: boom"


async def _stub_fail(argv, timeout):
    bad = dict(CANNED, ok=False, problems=["channels 0, expected 250"])
    return 1, json.dumps(bad)


original_child = A._verify_child

print("=== run_verify reads a clean report and logs why ===")
A._verify_child = _stub_child
result = asyncio.run(A.run_verify("123"))
check("ok", result["ok"] is True)
check("the facts survive", result["facts"]["channels"] == 250)
check("the argv carried the guild", "--guild" in _stub_child.argv)
snap = A.verify_snapshot()
check("the snapshot carries the line", "250 channels" in snap["line"], snap["line"])
check("the snapshot is not busy", snap["busy"] is False)
check("the snapshot remembers the guild", snap["guild"] == "123")
check("the badge map has this guild", snap["by_guild"].get("123", {}).get("ok") is True,
      json.dumps(snap["by_guild"]))
check("the badge carries the channel count", snap["by_guild"]["123"]["channels"] == 250,
      str(snap["by_guild"]["123"]))
check("the badge carries the line", "250 channels" in snap["by_guild"]["123"]["line"])

print("=== verify_summary says what is wrong when it is wrong ===")
check("a clean report ends in ok", A.verify_summary(CANNED).endswith("ok"), A.verify_summary(CANNED))
check("a problem is named", "channels 0" in A.verify_summary(dict(CANNED, problems=["channels 0"])),
      A.verify_summary(dict(CANNED, problems=["channels 0"])))
check("no facts falls back to the error",
      A.verify_summary({"error": "timed out after 45s"}) == "timed out after 45s")
check("no facts and no error still says something",
      A.verify_summary({}) == "could not read the guild back")

print("=== run_verify refuses to invent a report ===")
A._verify_child = _stub_timeout
result = asyncio.run(A.run_verify("123", timeout=45))
check("a timeout is not ok", result["ok"] is False)
check("the timeout is named", "timed out" in (result.get("error") or ""), str(result))
check("the snapshot mirrors it", A.verify_snapshot()["ok"] is False)

A._verify_child = _stub_garbage
result = asyncio.run(A.run_verify("123"))
check("unparseable stdout is not ok", result["ok"] is False)
check("the exit code is in the error", "exit 0" in (result.get("error") or ""), str(result))

A._verify_child = _stub_fail
result = asyncio.run(A.run_verify("123"))
check("a failing report keeps its problems", result["problems"] == ["channels 0, expected 250"], str(result["problems"]))
check("the snapshot does not claim ok", A.verify_snapshot()["ok"] is False)
check("the line carries the problem", "channels 0" in A.verify_snapshot()["line"])

print("=== update_verify runs one at a time ===")
A.VERIFY.update({"busy": True})
refused = asyncio.run(A.update_verify("123"))
check("a second read-back is refused", refused is None)
A.VERIFY.update({"busy": False})

print("=== POST /api/verify needs a guild, takes the panel's ===")
A._verify_child = _stub_child
write_cfg({"channels": 250})
A.deploy.write_panel({**A.deploy.PANEL_DEFAULTS, "last_guild": ""}, CFG)
status, payload = call(A.api_verify, {})
check("400 with nothing picked", status == 400, str(status))
check("the error says how to fix it", "guild" in payload["error"], payload["error"])

A.deploy.write_panel({**A.deploy.PANEL_DEFAULTS, "last_guild": "987654321098765432"}, CFG)
status, payload = call(A.api_verify, {})
check("200 once the panel names a server", status == 200, str(status))
check("it verified the panel's guild", _stub_child.argv[_stub_child.argv.index("--guild") + 1] == "987654321098765432",
      str(_stub_child.argv))
check("the line comes back with it", "250 channels" in payload["line"], payload["line"])

status, payload = call(A.api_verify, {"guild": "555555555555555555", "expect_channels": 9000,
                                       "expect_name": "GETFUCKED", "expect_icon": True})
check("200", status == 200, str(status))
check("an explicit guild wins",
      _stub_child.argv[_stub_child.argv.index("--guild") + 1] == "555555555555555555")
check("the expectation is clamped on the way out", "500" in _stub_child.argv, str(_stub_child.argv))
check("the name is passed", "--expect-name" in _stub_child.argv)

# A string flag is not a boolean. "false" used to be truthy here, so a read-back
# asked to skip the icon check demanded one, and a preview asked to send text
# only attached the pooled file.
before_argv = list(_stub_child.argv)
status, payload = call(A.api_verify, {"guild": "555555555555555555", "expect_icon": "false"})
check("a string expect_icon is a 400", status == 400, str(status))
check("the refusal names expect_icon", "expect_icon" in payload.get("error", ""),
      payload.get("error", ""))
check("no read-back was started for it", _stub_child.argv == before_argv, str(_stub_child.argv))

status, payload = call(A.api_preview, {"attach": "false"})
check("a string attach is a 400", status == 400, str(status))
check("the refusal names attach", "attach" in payload.get("error", ""), payload.get("error", ""))

A.VERIFY.update({"busy": True})
status, payload = call(A.api_verify, {"guild": "555555555555555555"})
check("409 while a read-back runs", status == 409, str(status))
check("the refusal is explained", "already running" in payload["error"], payload["error"])
A.VERIFY.update({"busy": False, "last": {}, "at": 0.0, "guild": ""})

print("=== an armed loop is the other reader ===")
sup = A.supervisor()
sup.state["enabled"] = True
badges_before = set(A.VERIFY["by_guild"])
status, payload = call(A.api_verify, {"guild": "555555555555555555"})
check("a read-back is refused while the loop is armed", status == 409, str(status))
check("the refusal says to disarm", "armed" in payload["error"], payload["error"])
status, payload = call(A.api_verify_all, {"guilds": ["111111111111111111"]})
check("a sweep is refused while the loop is armed", status == 409, str(status))
check("the sweep refusal says to disarm", "armed" in payload["error"], payload["error"])
check("neither refusal touched the badge map", set(A.VERIFY["by_guild"]) == badges_before,
      str(sorted(set(A.VERIFY["by_guild"]) ^ badges_before)))
sup.state["enabled"] = False
status, payload = call(A.api_verify, {"guild": "555555555555555555"})
check("disarming lets the read-back through", status == 200, str(status))

print("=== the supervisor holds a spawn while a read-back runs ===")
# The run's own read-back lands after note_exit, and note_exit already set
# next_at. With a short interval the next spawn used to land in the middle of
# that 45s read and rewrite the room under it.
saved_start = A.start_autopilot
saved_sleep = A.asyncio.sleep
spawned = []


async def _fake_start(spec):
    spawned.append(spec)
    return {"ok": True}


ticks = {"n": 0}


async def _fake_sleep(_seconds):
    ticks["n"] += 1
    if ticks["n"] > 2:
        raise A.asyncio.CancelledError


sup = A.supervisor()
sup.reset_counters()
sup.state.update({"enabled": True, "next_at": 0.0, "cycles_target": 0, "fails": 0})
A.start_autopilot = _fake_start
A.asyncio.sleep = _fake_sleep
A.VERIFY["busy"] = True
try:
    asyncio.run(A.supervisor_loop())
except A.asyncio.CancelledError:
    pass
check("a held tick spawns nothing", spawned == [], str(spawned))
A.VERIFY["busy"] = False
spawned.clear()
ticks["n"] = 0
try:
    asyncio.run(A.supervisor_loop())
except A.asyncio.CancelledError:
    pass
check("the tick after the read-back spawns", len(spawned) >= 1, str(spawned))
A.asyncio.sleep = saved_sleep
A.start_autopilot = saved_start
A.VERIFY["busy"] = False
sup.disarm("selftest done")

print("=== a sweep drops guild ids that are not ids ===")
A._verify_child = _stub_child
A.VERIFY["by_guild"].clear()
status, payload = call(A.api_verify_all,
                       {"guilds": ["111111111111111111", None, {"id": "222"}, True, "  ", 333333333333333333]})
check("200 with the ids that are ids", status == 200, str(status))
check("only the real ids were read",
      [row["guild"] for row in payload["results"]] == ["111111111111111111", "333333333333333333"],
      str([row["guild"] for row in payload.get("results") or []]))
A.VERIFY["by_guild"].clear()

print("=== a finished run picks the guild it should read back ===")
check("a live single-guild fleet run earns a read-back",
      A._auto_verify_guild(["nuke_fleet.py", "--bots", "b1", "--guilds", "123"]) == "123")
check("a comma list uses the first guild",
      A._auto_verify_guild(["nuke_fleet.py", "--guilds", "123,456"]) == "123")
check("--guilds=value parses too",
      A._auto_verify_guild(["nuke_fleet.py", "--guilds=123"]) == "123")
check("a dry run never earns one",
      A._auto_verify_guild(["nuke_fleet.py", "--guilds", "123", "--dry-run"]) == "")
check("a nuke-all has no guild",
      A._auto_verify_guild(["nuke_fleet.py", "--bots", "b1"]) == "")

print("=== a module run earns a look, a nuke is held to its budget ===")
check("a nuke claims the configured budget",
      A.read_back_plan("NUKE", ["nuke_fleet.py", "--guilds", "123"], 0, False)[1] is not None,
      str(A.read_back_plan("NUKE", ["nuke_fleet.py", "--guilds", "123"], 0, False)))
check("a super nuke is only looked at",
      A.read_back_plan("SUPER_NUKE", ["run_module.py", "--guild", "123"], 0, False) == ("123", None),
      str(A.read_back_plan("SUPER_NUKE", ["run_module.py", "--guild", "123"], 0, False)))
check("a clean exit is skipped - the bot may have left",
      A.read_back_plan("CLEAN", ["run_module.py", "--guild", "123"], 0, False) == ("", None))
check("a stopped run is skipped",
      A.read_back_plan("WEBHOOK", ["run_module.py", "--guild", "123"], 0, True) == ("", None))
check("a failed run is skipped",
      A.read_back_plan("WEBHOOK", ["run_module.py", "--guild", "123"], 1, False) == ("", None))
check("a dry module run is skipped",
      A.read_back_plan("WEBHOOK", ["run_module.py", "--guild", "123", "--dry-run"], 0, False) == ("", None))
check("an all-guild module run has no single guild",
      A.read_back_plan("SUPER_NUKE", ["run_module.py"], 0, False) == ("", None))

print("=== a body that is not JSON is a 400, not a 500 ===")


class _Req:
    """The slice of aiohttp's Request the guard touches."""

    method = "POST"
    content_type = "application/json"
    can_read_body = True

    def __init__(self, body=None, raises=None, content_type=None):
        self._body = body
        self._raises = raises
        if content_type is not None:
            self.content_type = content_type

    async def json(self):
        if self._raises is not None:
            raise self._raises
        return self._body


async def _raises_json(_request):
    raise json.JSONDecodeError("bad", "nope", 0)


async def _ok(_request):
    return web.Response(text="ran")


response = asyncio.run(A.json_body_guard(_Req(raises=json.JSONDecodeError("bad", "nope", 0)),
                                         _raises_json))
check("a malformed body is a 400", response.status == 400, str(response.status))
check("and it says what was wrong", b"body must be JSON" in response.body, str(response.body[:60]))

called = []


async def _records(_request):
    called.append(True)
    return web.Response(text="ran")


for bad in ([], "x", 7, None, True):
    called.clear()
    response = asyncio.run(A.json_body_guard(_Req(bad), _records))
    check(f"a JSON {type(bad).__name__} body is refused before the handler",
          response.status == 400 and not called, f"{response.status} called={bool(called)}")
    check("and the refusal names the shape",
          b"body must be a JSON object" in response.body, str(response.body[:60]))

response = asyncio.run(A.json_body_guard(_Req({"guild": "123456789012345678"}), _records))
check("a JSON object still runs the handler", response.status == 200 and called, str(response.status))

response = asyncio.run(A.json_body_guard(_Req(None, content_type="text/plain"), _raises_json))
check("a non-JSON content type is still a 400", response.status == 400, str(response.status))

# `fetch(url, {method: "POST", body: "[]"})` sends text/plain. The guard used to
# key off Content-Type, so that request skipped the check, reached the handler
# and raised AttributeError on the first `body.get`: 23 of 48 junk posts on the
# built app answered 500. The payload decides now, not the header.
for bad in ([], "x", 7, None, True):
    for label in ("text/plain", "application/octet-stream", ""):
        called.clear()
        response = asyncio.run(
            A.json_body_guard(_Req(bad, content_type=label), _records))
        check(
            f"a {type(bad).__name__} body labelled {label or 'nothing'} is refused",
            response.status == 400 and not called,
            f"{response.status} called={bool(called)}",
        )

called.clear()
response = asyncio.run(A.json_body_guard(_Req({"guild": "1"}, content_type="text/plain"), _records))
check("an object posted as text/plain still runs", response.status == 200 and called,
      str(response.status))

response = asyncio.run(A.json_body_guard(_Req(None, raises=ContentTypeError(None, ())), _records))
check("a decode error raised inside the handler is still a 400",
      response.status == 400, str(response.status))

print("=== the guard reading the body does not hide it from the handler ===")


class _ReadReq:
    """A request whose payload the guard already consumed: can_read_body False."""

    method = "POST"
    content_type = "application/json"
    can_read_body = False

    def __init__(self, body, length=20, encoding=""):
        self._body = body
        self.content_length = length
        self.headers = {"Transfer-Encoding": encoding} if encoding else {}

    async def json(self):
        return self._body


body = asyncio.run(A.request_body(_ReadReq({"guild": "424242424242424242"})))
check("a consumed payload still yields its object", body == {"guild": "424242424242424242"}, json.dumps(body))
body = asyncio.run(A.request_body(_ReadReq({"guild": "424242424242424242"}, length=0)))
check("a bodyless POST is an empty dict, not a 500", body == {}, json.dumps(body))
body = asyncio.run(A.request_body(_ReadReq({"guild": "424242424242424242"}, length=0, encoding="chunked")))
check("a chunked body is read even without a length", body == {"guild": "424242424242424242"}, json.dumps(body))
body = asyncio.run(A.request_body(_ReadReq([1, 2], length=20)))
check("a non-object body falls back to empty here (the guard 400s it first)",
      body == {}, json.dumps(body))

A._verify_child = original_child

print("=== the last read-back survives a restart ===")
A._verify_child = _stub_child
asyncio.run(A.run_verify("321"))
check("it was written beside the config", A.verify_path().is_file(), str(A.verify_path()))
saved_verify = json.loads(A.verify_path().read_text(encoding="utf-8"))
check("the guild is in the file", saved_verify["guild"] == "321", str(saved_verify.get("guild")))
check("the report is in the file", saved_verify["verify"]["facts"]["channels"] == 250)
check("the badge is in the file", saved_verify["by_guild"]["321"]["channels"] == 250,
      json.dumps(saved_verify.get("by_guild")))
A.VERIFY.update({"last": {}, "at": 0.0, "guild": "", "by_guild": {}})
A.load_verify()
check("a restart gets the guild back", A.verify_snapshot()["guild"] == "321",
      A.verify_snapshot()["guild"])
check("a restart gets the verdict back", A.verify_snapshot()["ok"] is True)
check("a restart gets the badges back", A.verify_snapshot()["by_guild"].get("321", {}).get("ok") is True,
      json.dumps(A.verify_snapshot()["by_guild"]))

print("=== a finished run empties the badges ===")
# The card said "46 ch · ok" for a guild holding one channel, because the badge
# was a read of the room from before the run. A run end has to forget them.
check("a badge list with rows is cleared", A.clear_stale_badges() is True)
check("the snapshot has no badges after", A.verify_snapshot()["by_guild"] == {},
      json.dumps(A.verify_snapshot()["by_guild"]))
check("the file has no badges after",
      not (json.loads(A.verify_path().read_text(encoding="utf-8")).get("by_guild") or {}),
      A.verify_path().read_text(encoding="utf-8")[:200])
check("clearing an empty list is a no-op", A.clear_stale_badges() is False)

print("=== a hand-mangled badge file does not take the panel down ===")
A.VERIFY["by_guild"] = {}
A.verify_path().write_text(json.dumps({
    "verify": {"ok": True, "facts": {"channels": 3}},
    "at": 5,
    "guild": "777777777777777777",
    "by_guild": {
        "77": {"ok": True, "at": 5, "line": "fine", "channels": 3},
        "": {"ok": True},
        "88": {"channels": "lots"},
        "99": "not a row",
    },
}), encoding="utf-8")
A.load_verify()
kept = A.verify_snapshot()["by_guild"]
check("the good row survives", kept.get("77", {}).get("channels") == 3, json.dumps(kept))
check("a bad channel count is dropped", "88" not in kept, json.dumps(kept))
check("a non-row is dropped", "99" not in kept, json.dumps(kept))
check("an empty guild id is dropped", "" not in kept, json.dumps(kept))
A.verify_path().unlink(missing_ok=True)

print("=== POST /api/verify refuses to read a half-built room ===")
original_alive = A.child_alive
A.child_alive = lambda: True
status, payload = call(A.api_verify, {"guild": "555555555555555555"})
check("409 while a run is active", status == 409, str(status))
check("the refusal says when to try again", "run is active" in payload["error"], payload["error"])
A.child_alive = original_alive

print("=== a manual read-back is a run too ===")
A.write_history([])
A._verify_child = _stub_child
status, payload = call(A.api_verify, {"guild": "444444444444444444"})
check("200", status == 200, str(status))
rows = A.read_history()
check("one row was written", len(rows) == 1, str(len(rows)))
row = rows[0] if rows else {}
check("it is a verify row", row.get("kind") == "verify", str(row.get("kind")))
check("exit 0 for a clean report", row.get("code") == 0, str(row.get("code")))
check("it names the guild", row.get("guild") == "444444444444444444", str(row.get("guild")))
check("it keeps the verdict line", "250 channels" in str(row.get("line")), str(row.get("line")))
check("it keeps the facts behind the verdict",
      (row.get("facts") or {}).get("channels") == 250 and
      (row.get("facts") or {}).get("sampled_pings") == 37, json.dumps(row.get("facts")))
check("it is not marked a dry run", row.get("dry_run") is False, str(row.get("dry_run")))

print("=== a read-back that cannot start says so instead of raising ===")
# A read-back is a child process like any run. A missing interpreter or a
# removed verify.py raised straight out of /api/verify as a 500 naming no file,
# and out of the run's own exit hook where it took the log pump with it.


async def _stub_no_interpreter(argv, timeout):
    raise OSError(2, "The system cannot find the file specified")


A.write_history([])
A._verify_child = _stub_no_interpreter
status, payload = call(A.api_verify, {"guild": "111111111111111111"})
check("200, not a 500", status == 200, f"{status} {payload}")
check("the read-back is reported as not ok", (payload.get("verify") or {}).get("ok") is False,
      str(payload)[:160])
check("the error names the start",
      "could not start the read-back" in ((payload.get("verify") or {}).get("error") or ""),
      str((payload.get("verify") or {}).get("error")))
check("the error carries the reason",
      "cannot find the file" in ((payload.get("verify") or {}).get("error") or ""),
      str((payload.get("verify") or {}).get("error")))
check("the busy flag came back down", A.VERIFY["busy"] is False, str(A.VERIFY["busy"]))
rows = A.read_history()
check("one row was still written", len(rows) == 1, str(len(rows)))
row = rows[0] if rows else {}
check("the row reads as a failure", row.get("code") == 1, str(row.get("code")))
check("the row's verdict says what happened",
      "could not start the read-back" in str(row.get("line")), str(row.get("line")))

A._verify_child = _stub_child

print("=== a read-back file with a junk timestamp does not stop the boot ===")
# load_verify() runs at import. "at": "soon" was a float() away from keeping the
# whole panel from starting, which is a heavy consequence for one bad scalar.
bad_verify = A.verify_path()
A.VERIFY["by_guild"].clear()
bad_verify.write_text(json.dumps({
    "verify": {"ok": True, "facts": {"channels": 4}, "problems": []},
    "at": "soon",
    "guild": "111111111111111111",
    "by_guild": {"111111111111111111": {"ok": True, "at": "later", "line": "x", "channels": 4}},
}), encoding="utf-8")
try:
    A.load_verify()
    check("the garbage timestamp reads as zero", A.VERIFY["at"] == 0.0, str(A.VERIFY["at"]))
    check("the saved report still loaded", (A.VERIFY["last"] or {}).get("ok") is True,
          str(A.VERIFY["last"]))
    check("the junk badge was dropped",
          "111111111111111111" not in A.VERIFY["by_guild"], str(A.VERIFY["by_guild"]))
finally:
    bad_verify.unlink()
    A.VERIFY["by_guild"].clear()
    A.VERIFY.update({"last": {}, "at": 0.0, "guild": ""})

print("=== the facts a row keeps are the six the panel renders ===")
raw = {
    "ok": True,
    "facts": {"channels": 3, "roles": 4, "roles_named": ["a", "b"], "topic_sample": ["x"]},
    "messages": {"sampled_pings": 9},
}
kept = A.compact_facts(raw)
check("the numbers are kept", kept["channels"] == 3 and kept["sampled_pings"] == 9,
      json.dumps(kept))
check("role names are dropped", "roles_named" not in kept, json.dumps(kept))
check("a topic sample is dropped", "topic_sample" not in kept, json.dumps(kept))
check("a failed read-back is all zeros", A.compact_facts({"error": "nope"}) == {
    "channels": 0, "text_channels": 0, "roles": 0, "topics": 0, "members": 0, "sampled_pings": 0,
}, json.dumps(A.compact_facts({"error": "nope"})))

print("=== verify all: one read per server, one row per read ===")
A.write_history([])
A.VERIFY["by_guild"] = {}
status, payload = call(A.api_verify_all, {"guilds": ["111111111111111111", "222222222222222222"]})
check("200", status == 200, str(status))
check("two results", len(payload.get("results") or []) == 2, json.dumps(payload)[:120])
check("both are ok", all(r.get("ok") for r in payload.get("results") or []))
check("the line counts them", "2/2 servers read back" in payload.get("line", ""), payload.get("line"))
check("both badges came back",
      set(payload.get("by_guild") or {}) == {"111111111111111111", "222222222222222222"},
      json.dumps(sorted(payload.get("by_guild") or {})))
check("two history rows", len(A.read_history()) == 2, str(len(A.read_history())))
mid = getattr(_stub_child, "snap", {}) or {}
check("the page is told the sweep size", (mid.get("sweep") or {}).get("total") == 2,
      json.dumps(mid.get("sweep")))
check("the page is told which server is being read",
      (mid.get("sweep") or {}).get("guild") == "222222222222222222",
      json.dumps(mid.get("sweep")))
check("the second read already counts the first", (mid.get("sweep") or {}).get("done") == 1,
      json.dumps(mid.get("sweep")))
check("the sweep is cleared afterwards", A.verify_snapshot()["sweep"] == {},
      json.dumps(A.verify_snapshot()["sweep"]))

A.VERIFY["busy"] = True
status, payload = call(A.api_verify_all, {"guilds": ["111111111111111111"]})
check("409 while a read is in flight", status == 409, str(status))
A.VERIFY["busy"] = False

original_alive = A.child_alive
A.child_alive = lambda: True
status, payload = call(A.api_verify_all, {"guilds": ["111111111111111111"]})
check("409 while a run is active", status == 409, str(status))
A.child_alive = original_alive

print("=== a clean nuke-all earns a read-back of every server ===")
check("a live nuke-all wants a sweep", A.wants_sweep("NUKE", ["nuke_fleet.py", "--bots", "b1"], 0) is True)
check("a dry nuke-all does not", A.wants_sweep("NUKE", ["nuke_fleet.py", "--dry-run"], 0) is False)
check("a failed nuke-all does not", A.wants_sweep("NUKE", ["nuke_fleet.py"], 1) is False)
check("a single-guild run reads one, not all",
      A.wants_sweep("NUKE", ["nuke_fleet.py", "--guilds", "77"], 0) is False)
check("an autopilot cycle is the supervisor's business",
      A.wants_sweep("AUTOPILOT", ["autopilot.py"], 0) is False)

A.write_history([])
A.VERIFY["by_guild"] = {}
A.VERIFY["sweep"] = {}
A._verify_child = _stub_child


async def _stub_inventory(force=False):
    _stub_inventory.forced = force
    return {"guilds": [{"id": "111111111111111111"}, {"id": "121212121212121212"}]}


original_hydrate = A.hydrate
A.hydrate = _stub_inventory
results = asyncio.run(A.auto_verify_all())
check("it read both servers",
      [row["guild"] for row in results or []]
      == ["111111111111111111", "121212121212121212"],
      json.dumps(results))
check("it refreshed the inventory first", getattr(_stub_inventory, "forced", False) is True)
check("it held each server to the configured budget",
      "--expect-channels" in getattr(_stub_child, "argv", []),
      str(getattr(_stub_child, "argv", [])))
check("it wrote a row per server", len(A.read_history()) == 2, str(len(A.read_history())))
A.hydrate = original_hydrate
A.VERIFY["by_guild"] = {}
A.VERIFY["sweep"] = {}

print("=== verify all with no list asks the inventory, not the client ===")
original_hydrate = A.hydrate


async def _stub_hydrate(force=False):
    _stub_hydrate.calls = getattr(_stub_hydrate, "calls", 0) + 1
    return {"guilds": [{"id": "900900900900900900", "name": "nine"}]}


A.hydrate = _stub_hydrate
A.write_history([])
status, payload = call(A.api_verify_all, {})
check("200 with an empty body", status == 200, str(status))
check("the inventory was asked", getattr(_stub_hydrate, "calls", 0) == 1)
check("the one server was read",
      [r["guild"] for r in payload.get("results") or []] == ["900900900900900900"],
      json.dumps(payload.get("results")))


async def _stub_empty(force=False):
    return {"guilds": []}


A.hydrate = _stub_empty
status, payload = call(A.api_verify_all, {})
check("400 when there is nothing to read", status == 400, str(status))

# `guild` is the single-server key. Reading it as an empty filter swept every
# server in the panel, which spends a verify child per guild and answers for
# servers nobody asked about.
_stub_empty.calls = 0
status, payload = call(A.api_verify_all, {"guild": "900900900900900900"})
check("a single-server key on the sweep route is refused", status == 400, str(status))
check("the refusal names guilds", "guilds" in (payload.get("error") or ""), str(payload.get("error")))
check("a refused sweep never hydrates", getattr(_stub_empty, "calls", 0) == 0)
A.hydrate = original_hydrate
A._verify_child = original_child

print("=== a sweep is cut at its own budget, not per server ===")
# One 45s ceiling per server and no ceiling on the sweep: twenty-five servers no
# bot could see ran up to eighteen minutes inside a single /api/verify_all
# request, with VERIFY["busy"] holding every other read-back off the whole time.
import time as _time  # noqa: E402

original_child = A._verify_child
original_budget = A.VERIFY_SWEEP_SECONDS


async def _slow_visible(argv, timeout):
    await asyncio.sleep(0.25)
    return 0, json.dumps(dict(CANNED, ok=False, problems=["no bot could see the guild"]))


A._verify_child = _slow_visible
A.VERIFY_SWEEP_SECONDS = 3.5
A.write_history([])
A.VERIFY["by_guild"] = {}
sweep_ids = [f"157677447726445{index:03d}" for index in range(10)]
started = _time.monotonic()
rows = asyncio.run(A.run_verify_sweep(sweep_ids))
took = _time.monotonic() - started
reached = [row for row in rows if not row.get("unread")]
unread = [row for row in rows if row.get("unread")]
check("the sweep comes back inside its budget", took < 3.0, f"{took:.2f}s")
check("every server gets a row", len(rows) == len(sweep_ids), str(len(rows)))
check("the ones it reached were read", len(reached) >= 1, str(len(reached)))
check("the rest are named as unread", len(unread) == len(rows) - len(reached), str(len(unread)))
check("an unread row says why", "budget" in (unread[0].get("line") or ""), str(unread[0]))
check("an unread row is not a pass", unread[0].get("ok") is False, str(unread[0]))
check("the busy flag came back down", A.VERIFY["busy"] is False)
check("the sweep state is cleared", A.VERIFY["sweep"] == {}, str(A.VERIFY["sweep"]))
line = A.sweep_summary(rows, 0)
check("the summary does not claim all ok", "all ok" not in line, line)
check("the summary names the unread ones", "not read" in line, line)
check("the unread ones are counted, not listed as mismatches",
      f"{len(unread)} not read" in line, line)
check("the unread reason is not quoted as a failure", "budget" not in line, line)
check("and the real failure is still named", "GETFUCKED" in line, line)

A.VERIFY["by_guild"] = {}
only_unread = [{"guild": "1", "ok": False, "unread": True, "line": "not read: budget"},
               {"guild": "2", "ok": False, "unread": True, "line": "not read: budget"}]
line = A.sweep_summary(only_unread, 0)
check("an all-unread sweep counts none as read", line.startswith("0/2"), line)
check("an all-unread sweep names the count", "2 not read" in line, line)

mixed = [{"guild": "3", "ok": True, "line": "a · ok"},
         {"guild": "4", "ok": False, "line": "gone · 404"},
         {"guild": "5", "ok": False, "unread": True, "line": "not read: budget"}]
line = A.sweep_summary(mixed, 0)
check("a mixed sweep still names the real failure", "mismatch: gone" in line, line)
check("and counts the unread beside it", line.endswith("· 1 not read"), line)
check("the unread reason is not repeated as a mismatch", "not read: budget" not in line, line)
A.VERIFY_SWEEP_SECONDS = original_budget
A._verify_child = original_child
A.VERIFY["by_guild"] = {}
A.write_history([])

print("=== a sweep's failure line names the server, not the timestamp ===")
A.VERIFY["by_guild"] = {"5": {"ok": False, "line": "badplace · channels 3 · roles 1 · topics 0 · channels 3 < expected 250"}}
line = A.sweep_summary([{"guild": "555555555555555555", "ok": False, "line": "badplace · something"}])
check("it names the guild", "badplace" in line, line)
check("it counts the good ones", line.startswith("0/1"), line)

# The cap is 25 read-backs per sweep. Six extra servers used to vanish: the
# line read "25/25 · all ok" and the operator had no way to know.
check("a full sweep does not mention a cap",
      "cap" not in A.sweep_summary([{"guild": "1", "ok": True, "line": "a · ok"}]), "")
capped = A.sweep_summary([{"guild": "1", "ok": True, "line": "a · ok"}], skipped=6)
check("a capped sweep says how many were not read", "6" in capped and "cap" in capped, capped)
check("a capped sweep still counts the whole inventory", capped.startswith("1/7"), capped)

# 24 servers no bot could see used to paste the same sentence 24 times.
REPEAT = {"ok": False, "line": "no bot could see the guild — b1: guild not visible to this bot"}
many = A.sweep_summary([dict(REPEAT, guild=str(i)) for i in range(1, 25)])
check("repeated reasons are named once", many.count("no bot could see the guild") == 1, many)
check("a long mismatch list is short", len(many) < 200, str(len(many)))
mixed = A.sweep_summary([
    {"guild": "1", "ok": False, "line": "empty · channels 0"},
    {"guild": "2", "ok": False, "line": "walled · channels 3"},
    {"guild": "3", "ok": False, "line": "gone · 404"},
    {"guild": "4", "ok": False, "line": "readless · timeout"},
])
check("three reasons are listed", "empty" in mixed and "walled" in mixed and "gone" in mixed, mixed)
check("the fourth reason is counted", "+1 more reasons" in mixed, mixed)

print("=== run history: open, close, newest first, capped ===")
A.write_history([])
row = A.open_run(["nuke_fleet.py", "--bots", "b1,b2", "--guilds", "42"], "nuke")
check("the row is on disk", len(A.read_history()) == 1)
check("it names the guild", row["guild"] == "42", str(row.get("guild")))
check("it names the bots", row["bots"] == "b1,b2", str(row.get("bots")))
check("code starts unknown", row["code"] is None, str(row.get("code")))

# The module launcher passes its scope as --guild, not --guilds. A purge row
# that does not name its server is one the operator cannot place later.
module_row = A.open_run(
    ["run_module.py", "--module", "purge", "--config", "cfg.json",
     "--bots", "b1", "--guild", "1576774477264457858"],
    "purge",
)
check("a module run names its guild", module_row["guild"] == "1576774477264457858",
      repr(module_row.get("guild")))
equals_row = A.open_run(["run_module.py", "--guild=99"], "nuke")
check("--guild= is read too", equals_row["guild"] == "99", repr(equals_row.get("guild")))
A.write_history([])
row = A.open_run(["nuke_fleet.py", "--bots", "b1,b2", "--guilds", "42"], "nuke")
A.METRICS["pings"] = 99
A.close_run(row, 0, last="[b1] [PURGE] deleted 30/30")
saved = A.read_history()[-1]
check("the exit code is stamped", saved["code"] == 0, str(saved.get("code")))
check("the end time is stamped", saved["ended"] > 0, str(saved.get("ended")))
check("the pings are stamped", saved["pings"] == 99, str(saved.get("pings")))
# The detail pane calls this column "verdict". It was never written, so every
# row opened on the same dash.
check("the last line the child printed is kept",
      saved.get("line") == "[b1] [PURGE] deleted 30/30", repr(saved.get("line")))
row = A.open_run(["nuke_fleet.py", "--guilds", "42"], "nuke")
A.close_run(row, 0, last="x" * 400)
check("a long line is capped, not stored whole",
      len(A.read_history()[-1].get("line") or "") == 240, str(len(A.read_history()[-1].get("line") or "")))
A.close_run(row, 0, last="")
check("a silent run keeps the field empty, not None",
      A.read_history()[-1].get("line") == "", repr(A.read_history()[-1].get("line")))

print("=== the verdict is the last thing the run said about the work ===")
for text, want in (
    ("  b1  exit 0", False),
    ("  b1  exit 1", False),
    ("  b1                     1,200 pings", False),
    ("  total pings       : 1,200", False),
    ("failed: b2", False),
    ("Mass DM finished in 4.5s", False),
    ("[b1] [DM] kai cenats barber#8581 ready \u2014 2 guild(s)", False),
    ("[b1] [DM] kai cenats barber#8581 ready - 2 guild(s)", False),
    ("[b1] [DM] 1 guild(s) in scope: faggot", False),
    ("[b1] [DM] gateway closed \u2014 exiting", False),
    ("[b1] [DM] done \u2014 120 DMs", True),
    ("[b1] [SILENT] 1576: no targets \u2014 walked 5 member(s): 4 bot(s), 1 admin", True),
    ("[b1] [NUKE] sent 1,200 messages", True),
    # discord.py transport noise is not a verdict.
    ("[b1] [2026-11-30 19:26:38] [WARNING ] discord.webhook.async_: Webhook ID 1 is "
     "rate limited. Retrying in 1.79 seconds.", False),
    ("[b1] [2026-11-30 19:26:38] [ERROR   ] discord.gateway: Shard ID None has "
     "connected to Discord", False),
    ("[b1] [NUKE] created 3, failed 1", True),
    ("report       : C:\\Users\\x\\AppData\\Local\\Temp\\opencode\\autopilot.jsonl", False),
    # Loop closes on a tally block, and the tally is bookkeeping: "cycles       :
    # 1 (1 verified)" was beating the cycle line that said what the cycle did.
    ("cycles       : 1 (1 verified)", False),
    ("cycles       : 4 (3 verified)", False),
    ("cycle 1 ok \u00b7 guild 'faggot' \u00b7 3 channels \u00b7 15 pings in sample", True),
    # The ping total is already the row's own counter; it is not a verdict.
    ("total pings  : 15", False),
):
    check(f"verdict {'keeps' if want else 'skips'}: {text[:52]}", A.verdict_text(text) is want)
A.write_history([])
row = A.open_run(["nuke_fleet.py", "--bots", "b1,b2", "--guilds", "42"], "nuke")
A.METRICS["pings"] = 99
A.close_run(row, 0)

A.open_run(["nuke_fleet.py", "--guilds", "43", "--dry-run"], "nuke")
check("a dry run is recorded as one", A.read_history()[-1]["dry_run"] is True)
check("a dry run has no guild to verify", A.read_history()[-1]["guild"] == "")
newest = A.history_snapshot()
check("newest first", newest[0]["guild"] == "" and newest[-1]["guild"] == "42", str([r["guild"] for r in newest]))
check("the snapshot is bounded", len(A.history_snapshot(1)) == 1)

print("=== a nuke row carries what the read-back found ===")
A.write_history([])
row = A.open_run(["nuke_fleet.py", "--guilds", "48"], "nuke")
A.close_run(row, 0, last="[NUKE] exited code=0")
FACTS = {"name": "mine", "channels": 46, "text_channels": 46, "roles": 48,
         "topics": 45, "members": 6, "sampled_pings": 230}
A.stamp_facts(row, FACTS)
saved = A.read_history()[-1]
check("the facts ride on the row", saved.get("facts") == FACTS, str(saved.get("facts")))
check("a write says so, so the panel can refresh", A.stamp_facts(row, FACTS) is True)
check("the verdict and the facts coexist",
      saved.get("line") == "[NUKE] exited code=0", repr(saved.get("line")))
A.stamp_facts(row, {})
check("an empty read-back does not erase the row",
      A.read_history()[-1].get("facts") == FACTS, str(A.read_history()[-1].get("facts")))
check("an empty read-back is not a write", A.stamp_facts(row, {}) is False)
A.stamp_facts(None, FACTS)
check("a missing row is not a write either", A.stamp_facts({"id": "no-such-row"}, FACTS) is False)
check("a missing row is not an error", len(A.history_snapshot()) == 1, str(len(A.history_snapshot())))
A.write_history([])

print("=== a stopped run is recorded as stopped, not failed ===")
row = A.open_run(["run_module.py", "super_nuke", "--guilds", "44"], "super_nuke")
check("a fresh row is not stopped", row["stopped"] is False, str(row.get("stopped")))
A.close_run(row, 1, stopped=True)
saved = A.read_history()[-1]
check("the stop is stamped", saved["stopped"] is True, str(saved.get("stopped")))
check("the exit code is still recorded", saved["code"] == 1, str(saved.get("code")))
row = A.open_run(["nuke_fleet.py", "--guilds", "45"], "nuke")
A.close_run(row, 1)
check("a plain exit 1 is not a stop", A.read_history()[-1]["stopped"] is False,
      str(A.read_history()[-1].get("stopped")))
A.write_history([])

print("=== a row left open by a dead panel is marked interrupted ===")
A.write_history([])
first = A.open_run(["nuke_fleet.py", "--guilds", "46"], "nuke")
second = A.open_run(["nuke_fleet.py", "--guilds", "47"], "nuke")
check("two rows opened back to back get different ids", first["id"] != second["id"],
      f"{first['id']} vs {second['id']}")
A.close_run(second, 0)
saved = A.read_history()[-1]
check("closing the second stamps the second", saved["id"] == second["id"] and saved["code"] == 0,
      f"{saved.get('id')} code={saved.get('code')}")
check("the first is still open", A.read_history()[-2]["ended"] == 0,
      str(A.read_history()[-2].get("ended")))
check("one open row to repair", A.mark_interrupted_runs() == 1,
      "repaired")
saved = A.read_history()[-2]
check("the open row is interrupted", saved.get("interrupted") is True, str(saved.get("interrupted")))
check("it gets an end time", saved["ended"] >= saved["started"], str(saved.get("ended")))
check("the finished row is untouched", A.read_history()[-1].get("interrupted") is None,
      str(A.read_history()[-1].get("interrupted")))
check("a second pass changes nothing", A.mark_interrupted_runs() == 0,
      str(A.mark_interrupted_runs()))
A.write_history([])

for index in range(60):
    A.open_run(["nuke_fleet.py", "--guilds", str(index)], "nuke")
check("the file is capped at the limit", len(A.read_history()) == A.HISTORY_LIMIT,
      str(len(A.read_history())))
A.write_history([])

print("=== a summary line that reports zero failures is not red ===")
# Omega prints every phase as a dict. "failed': 0" - with the quote - never
# matched the old zero-check, so a clean pipeline painted six phases red and
# taught the operator to ignore red.
for text in (
    "[b1] [OMEGA] purge: {'channels': 0, 'deleted': 0, 'failed': 0}",
    "[b1] [OMEGA] god: {'god_role': True, 'granted': 5, 'failed': 0}",
    "[b1] [OMEGA] ban: {'banned': 0, 'failed': 0}",
    "SUPER_NUKE] done — 240 pings, 0 failed",
    "[b1] [PURGE] wipe 25/30 done (ok=25 fail=0)",
    "errors: 0",
):
    check(f"clean: {text[12:52]}", A._classify(text) != "bad", A._classify(text))

for text in (
    "[b1] [OMEGA] purge: {'channels': 0, 'deleted': 0, 'failed': 3}",
    "Traceback (most recent call last):",
    "[b1] channel create failed",
    "created 4, failed 2",
    "0 passed, 0 failed, 3 failed",
    "429 rate limited",
):
    want = "warn" if "429" in text else "bad"
    check(f"red: {text[:48]}", A._classify(text) == want, A._classify(text))

print("=== the pings chip counts every module's wording ===")
# A live nuke printed "[NUKE] sent 20 messages" and the chip stayed at 0: the
# parser only knew the word "pings". Every module says it differently.
A.METRICS.update({"pings": 0, "bans": 0})
for text, want in (
    ("[b1] [NUKE] sent 20 messages", 20),
    ("[b1] [WEBHOOK] done - 480 webhook messages", 480),
    ("[b1] [WEBHOOK] done \u2014 120 webhook messages", 120),
    ("[b1] [OMEGA] flood: {'messages': 512, 'pings': 400, 'files': 4, 'failed': 0}", 512),
    ("[b1] [SUPER_NUKE] done - 240 pings, 0 failed", 240),
    ("[b1] [NUKE] sent 1,200 messages", 1200),
    ("[b1] [LOOP] cycle done \u2014 3 channels, 12 messages", 12),
    ("[b1] [DM] done \u2014 120 DMs", 120),
    ("[b1] [DM] done - 1 DM", 1),
):
    A.METRICS["pings"] = 0
    A.parse_metrics(text)
    check(f"counted: {text[12:60]}", A.METRICS["pings"] == want, str(A.METRICS["pings"]))
# The chip is a running high-water mark. A later phase that sent nothing must
# not wipe the total a previous phase reported.
A.METRICS["pings"] = 1200
A.parse_metrics("[b1] [OMEGA] invites: {'invites': 0, 'deleted': 0}")
A.parse_metrics("[b1] [OMEGA] purge: {'channels': 0, 'deleted': 0, 'failed': 0}")
check("a smaller later count never lowers the chip", A.METRICS["pings"] == 1200,
      str(A.METRICS["pings"]))
A.parse_metrics("[b1] [OMEGA] flood: {'messages': 6144, 'pings': 5000}")
check("a bigger count still raises it", A.METRICS["pings"] == 6144, str(A.METRICS["pings"]))
# A fleet run prints one row per bot, then the sum. Rows alone would stop at
# the busiest bot; the summary is the number the operator is looking for.
A.METRICS["pings"] = 0
A.parse_metrics("  b1                     20 pings   3.2 msg/s")
A.parse_metrics("  b2                     64 pings   4.0 msg/s")
check("a fleet row counts its bot", A.METRICS["pings"] == 64, str(A.METRICS["pings"]))
A.parse_metrics("  total pings       : 8,400")
check("the fleet total beats the busiest bot", A.METRICS["pings"] == 8400,
      str(A.METRICS["pings"]))
A.METRICS["bans"] = 0
A.parse_metrics("[b1] [OMEGA] ban: {'banned': 7, 'failed': 0}")
check("bans are counted from the dict too", A.METRICS["bans"] == 7, str(A.METRICS["bans"]))
A.METRICS["bans"] = 0
A.parse_metrics("[b1] [SILENT] 12 banned, 0 failed")
check("a silent ban's sentence counts its bans", A.METRICS["bans"] == 12, str(A.METRICS["bans"]))
A.parse_metrics("[b1] [SILENT] 0 banned, 3 failed")
check("a later zero does not lower the ban count", A.METRICS["bans"] == 12, str(A.METRICS["bans"]))
A.parse_metrics("[b1] [SILENT] banning 40")
check("a plan to ban is not a ban", A.METRICS["bans"] == 12, str(A.METRICS["bans"]))
A.METRICS.update({"pings": 0, "bans": 0})

print("=== a finished run does not leave its rate on the strip ===")


class _FakeStdout:
    def __init__(self, lines):
        self.lines = list(lines)

    async def readline(self):
        return self.lines.pop(0) if self.lines else b""


class _FakeProc:
    """Enough of a subprocess for pump(): a line stream and an exit code."""

    def __init__(self, lines):
        self.stdout = _FakeStdout(lines)

    async def wait(self):
        return 0


saved_proc = A.RUN.get("proc")
proc = _FakeProc([b"12.3 msg/s\n", b"done - 240 pings, 0 failed\n"])
A.RUN.update({"proc": proc, "kind": "test", "started": 0.0, "argv": [], "row": None,
              "stopped": False})
A.METRICS.update({"msg_s": 12.3, "bans": 5, "phase": "flood", "pings": 0})
try:
    asyncio.run(A.pump(proc, "TEST"))
finally:
    A.RUN["proc"] = saved_proc
check("the rate is cleared on exit", A.METRICS["msg_s"] == 0.0, str(A.METRICS["msg_s"]))
check("the ban rate is cleared too", A.METRICS["bans"] == 0, str(A.METRICS["bans"]))
check("the phase goes back to idle", A.METRICS["phase"] == "", str(A.METRICS["phase"]))
check("the run's ping total stays", A.METRICS["pings"] == 240, str(A.METRICS["pings"]))
A.METRICS.update({"pings": 0, "bans": 0, "msg_s": 0.0, "phase": ""})

print("=== two spawns in one tick cannot both win ===")
# child_alive() is read, then process creation awaits. A double-click on Nuke
# (or a click racing the supervisor) used to slip a second child past the
# check; the second overwrote RUN and the first kept nuking untracked.
saved_exec = A.asyncio.create_subprocess_exec
saved_adopt = A._adopt_into_job
launched = []


release = asyncio.Event()


class _RaceProc:
    """A child that stays alive until the test lets it exit."""

    pid = 4242
    returncode = None

    def __init__(self):
        self.stdout = _FakeStdout([])

    async def wait(self):
        await release.wait()
        return 0


async def _slow_exec(*_argv, **_kwargs):
    await asyncio.sleep(0.05)  # the window the second request used to slip through
    proc = _RaceProc()
    launched.append(proc)
    return proc


A.asyncio.create_subprocess_exec = _slow_exec
A._adopt_into_job = lambda _pid: None
try:
    async def _both():
        results = await asyncio.gather(
            A.spawn(["python", "-c", "pass"], "test"),
            A.spawn(["python", "-c", "pass"], "test"),
        )
        await asyncio.sleep(0.05)  # the loser's refusal has landed by now
        release.set()
        await asyncio.sleep(0.05)  # let the winning child's pump finish
        return results

    first, second = asyncio.run(_both())
finally:
    A.asyncio.create_subprocess_exec = saved_exec
    A._adopt_into_job = saved_adopt
check("exactly one spawn won", [first.get("ok"), second.get("ok")].count(True) == 1,
      str([first, second]))
check("exactly one child was launched", len(launched) == 1, str(len(launched)))
check("the refusal names the active run",
      "already active" in (first.get("error") or second.get("error") or ""),
      str([first, second]))
check("the run slot is clean again", A.RUN["proc"] is None, str(A.RUN["proc"]))

print("=== a run waits for a read-back, like the loop does ===")
# VERIFY busy means a 45s sample is in flight. A run that starts inside it
# rewrites the room the read-back is describing; the badge then lands on a room
# that no longer exists. The supervisor already holds its own spawn for this.
A.VERIFY.update({"busy": True})
held = asyncio.run(A.spawn(["python", "-c", "pass"], "test"))
A.VERIFY.update({"busy": False})
check("the spawn is refused while a read-back runs",
      held.get("ok") is False and "read-back" in (held.get("error") or ""), str(held))
check("no child was launched for it", A.RUN["proc"] is None, str(A.RUN["proc"]))

print("=== GET /api/log/export is the whole ring as a file ===")
A.LOG.clear()
A.log("hello from the selftest")
A.log("and a second line", "warn")
res = asyncio.run(A.api_log_export(Req({}, {})))
check("200", res.status == 200, str(res.status))
check("plain text", res.content_type == "text/plain", res.content_type)
check("an attachment", "attachment" in (res.headers.get("Content-Disposition") or ""),
      str(res.headers.get("Content-Disposition")))
exported = res.text
check("the lines are there", "hello from the selftest" in exported and "and a second line" in exported)
check("each line is stamped", exported.splitlines()[0][:4].isdigit(), exported.splitlines()[0][:20])
check("the level rides along", "warn" in exported)
check("the file ends in one newline", exported.endswith("\n") and not exported.endswith("\n\n"))

print("=== config writes are atomic ===")
# A child opens config.json at start-up and verify.py opens it on every
# read-back. write_text truncates first: a save landing in that window left the
# reader with half a file.
A.atomic_write_json(CFG, {"bots": BOTS, "omega": BASE_OMEGA})
check("the written file is valid JSON",
      json.loads(CFG.read_text(encoding="utf-8"))["omega"]["channels"] == BASE_OMEGA["channels"])
check("no temp file is left behind", not (TMP / "config.json.tmp").exists())
saved_text = CFG.read_text(encoding="utf-8")
real_replace = Path.replace


def _boom(self, target):
    raise OSError("disk full")


Path.replace = _boom
try:
    try:
        A.atomic_write_json(CFG, {"bots": [], "omega": {"channels": 1}})
        raised = False
    except OSError:
        raised = True
finally:
    Path.replace = real_replace
check("a failed replace raises instead of lying", raised)
check("the live config survived the failed write", CFG.read_text(encoding="utf-8") == saved_text)
(TMP / "config.json.tmp").unlink(missing_ok=True)

# Windows fails a replace while another process holds the target open; a reader
# that is a few milliseconds into config.json must not turn a save into an error.
calls = {"n": 0}


def _busy_once(self, target):
    calls["n"] += 1
    if calls["n"] < 3:
        raise PermissionError("held open")
    return real_replace(self, target)


Path.replace = _busy_once
try:
    A.atomic_write_json(CFG, {"bots": BOTS, "omega": BASE_OMEGA, "panel": {"selected": ["b1"]}})
    retried = True
except OSError:
    retried = False
finally:
    Path.replace = real_replace
check("a busy target is retried", retried and calls["n"] == 3, str(calls["n"]))
check("the retry wrote the payload",
      json.loads(CFG.read_text(encoding="utf-8"))["panel"]["selected"] == ["b1"])
check("the retry left no temp file", not (TMP / "config.json.tmp").exists())

print("=== GET /api/log: the cursor is a number or a 400 ===")
A.LOG.clear()
A.log("first line")
first_seq = A.LOG[-1]["seq"]
A.log("second line")
status, payload = call(A.api_log, query={"since": "abc"}, method="GET")
check("junk since is a 400, not a 500", status == 400, str(status))
check("the reason names the cursor", payload.get("error") == "since must be a number",
      payload.get("error", ""))
status, payload = call(A.api_log, query={"since": "0"}, method="GET")
check("a zero cursor returns the ring", status == 200 and len(payload["rows"]) == 2,
      str(payload.get("rows")))
status, payload = call(A.api_log, query={"since": str(first_seq)}, method="GET")
check("a cursor past a line skips it", [row["text"] for row in payload["rows"]] == ["second line"],
      str([row["text"] for row in payload["rows"]]))
status, payload = call(A.api_log, query={"since": "-5"}, method="GET")
check("a negative cursor floors at zero", status == 200 and len(payload["rows"]) == 2,
      str(payload.get("rows")))
status, payload = call(A.api_log, query={}, method="GET")
check("no cursor returns the ring", status == 200 and len(payload["rows"]) == 2,
      str(payload.get("rows")))
status, payload = call(A.api_log, query={"since": ""}, method="GET")
check("a blank cursor returns the ring", status == 200 and len(payload["rows"]) == 2,
      str(payload.get("rows")))

print("=== content: the pools, the hook name, the knob ===")
write_cfg({"channels": 20, "attach_every": 4},
          channel_messages=["  alpha {i}  ", "", "beta {i}", 7],
          webhook_messages=["hook {i}"],
          webhook_name="  omega-{rand}  ",
          media=["captured.png", "https://example.test/a.png", "captured.png",
                 "ftp://example.test/b.png", "../escape.png", "C:\\tmp\\c.png"])

snapshot = A.content_snapshot()
check("the channel pool is cleaned", snapshot["channel_messages"] == ["alpha {i}", "beta {i}"],
      str(snapshot["channel_messages"]))
check("the webhook pool is read", snapshot["webhook_messages"] == ["hook {i}"],
      str(snapshot["webhook_messages"]))
check("the webhook name is trimmed", snapshot["webhook_name"] == "omega-{rand}",
      str(snapshot["webhook_name"]))
check("attach_every comes out of the omega block", snapshot["attach_every"] == 4,
      str(snapshot["attach_every"]))
check("a duplicate ref is dropped",
      snapshot["media"].count("captured.png") == 1, str(snapshot["media"]))
check("an https ref survives", "https://example.test/a.png" in snapshot["media"],
      str(snapshot["media"]))
check("a non-http scheme is dropped",
      not any(ref.startswith("ftp://") for ref in snapshot["media"]), str(snapshot["media"]))
check("a traversal is dropped",
      not any(".." in ref for ref in snapshot["media"]), str(snapshot["media"]))
check("a windows path is dropped",
      not any("\\" in ref for ref in snapshot["media"]), str(snapshot["media"]))
check("every limit is reported",
      set(snapshot["limits"]) == {"messages", "chars", "media", "bytes"}, str(snapshot["limits"]))

check("clean_messages refuses a non-list", A.clean_messages("nope") is None)
check("clean_messages drops blanks and non-strings",
      A.clean_messages(["a", "", " ", None, 3, "b"]) == ["a", "b"],
      str(A.clean_messages(["a", "", " ", None, 3, "b"])))
check("clean_messages caps the row count",
      len(A.clean_messages([f"m{index}" for index in range(200)])) == A.CONTENT_MAX_MESSAGES,
      str(len(A.clean_messages([f"m{index}" for index in range(200)]))))
check("clean_messages caps the length",
      len(A.clean_messages(["x" * 5000])[0]) == A.CONTENT_MAX_CHARS,
      str(len(A.clean_messages(["x" * 5000])[0])))
check("clean_media_refs refuses a non-list", A.clean_media_refs("nope") is None)
check("safe_media_name refuses an exe", A.safe_media_name("payload.exe") is None)
check("safe_media_name refuses an empty name", A.safe_media_name("") is None)
check("safe_media_name strips the directory", A.safe_media_name("C:\\tmp\\pic.png") == "pic.png",
      str(A.safe_media_name("C:\\tmp\\pic.png")))
check("the media dir sits beside the config", A.media_dir() == CFG.parent / "media",
      str(A.media_dir()))

status, payload = call(A.api_content, {
    "channel_messages": ["one {i}", "  ", "two {i}"],
    "webhook_messages": ["wh {i}"],
    "webhook_name": "h-{rand}",
    "attach_every": 7,
})
check("POST /api/content is 200", status == 200, f"{status} {payload}")
check("the response echoes the cleaned pool",
      payload["content"]["channel_messages"] == ["one {i}", "two {i}"],
      str(payload["content"]["channel_messages"]))
check("the response echoes the knob", payload["content"]["attach_every"] == 7,
      str(payload["content"]["attach_every"]))
disk = on_disk()
check("the pool reached the file", disk["channel_messages"] == ["one {i}", "two {i}"],
      str(disk.get("channel_messages")))
check("the webhook pool reached the file", disk["webhook_messages"] == ["wh {i}"],
      str(disk.get("webhook_messages")))
check("the name reached the file", disk["webhook_name"] == "h-{rand}", str(disk.get("webhook_name")))
check("the knob reached the omega block", disk["omega"]["attach_every"] == 7,
      str(disk["omega"].get("attach_every")))
check("the bots are still there", len(disk["bots"]) == 4, str(len(disk.get("bots") or [])))

status, payload = call(A.api_content, {"channel_messages": "not a list"})
check("a non-list pool is a 400", status == 400, str(status))
status, payload = call(A.api_content, {"media": [7, {}]})
check("a media list with nothing usable is a 400, not a silent wipe",
      status == 400, str(status))
status, payload = call(A.api_content, {"media": []})
check("an explicit empty list still clears the pool", status == 200, str(status))
status, payload = call(A.api_content, {"attach_every": "lots"})
check("a non-numeric knob is a 400", status == 400, str(status))
status, payload = call(A.api_content, {})
check("an empty body is a 400", status == 400, str(status))
status, payload = call(A.api_content, {"attach_every": 900})
check("the knob is clamped, not refused", status == 200 and on_disk()["omega"]["attach_every"] == 100,
      f"{status} {on_disk()['omega'].get('attach_every')}")
status, payload = call(A.api_content, {"media": ["..\\x.png", "https://ok.test/a.png"]})
check("a bad ref is dropped rather than refused",
      status == 200 and payload["content"]["media"] == ["https://ok.test/a.png"],
      str(payload.get("content", {}).get("media")))

# Discord takes a webhook avatar as a URL only, so a path must be refused here
# with a reason instead of being saved and silently ignored at send time.
status, payload = call(A.api_content, {"webhook_avatar": "C:/tmp/avatar.png"})
check("a webhook avatar that is a path is a 400", status == 400, f"{status} {payload}")
check("the avatar refusal says what to send instead",
      "http(s) URL" in (payload.get("error") or ""), str(payload.get("error")))
status, payload = call(A.api_content, {"webhook_avatar": "https://cdn.test/avatar.png"})
check("an https webhook avatar is saved", status == 200
      and on_disk().get("webhook_avatar") == "https://cdn.test/avatar.png",
      f"{status} {on_disk().get('webhook_avatar')}")
status, payload = call(A.api_content, {"webhook_avatar": ""})
check("an empty avatar clears it", status == 200 and on_disk().get("webhook_avatar") == "",
      f"{status} {on_disk().get('webhook_avatar')}")

# Branding during runs: off by default, and a saved true reaches the file the
# engine reads, so a nuke leaves the guild's own name and icon alone.
status, payload = call(A.api_content, {})
check("branding is rewritten by default", A.content_snapshot()["keep_branding"] is False,
      str(A.content_snapshot().get("keep_branding")))
status, payload = call(A.api_content, {"keep_branding": True})
check("keep_branding round-trips", status == 200
      and on_disk().get("keep_branding") is True
      and payload["content"]["keep_branding"] is True,
      f"{status} {on_disk().get('keep_branding')}")
status, payload = call(A.api_content, {"keep_branding": False})
check("it can be turned off again", status == 200 and on_disk().get("keep_branding") is False,
      f"{status} {on_disk().get('keep_branding')}")

# `bool("false")` is True: the string form of the flag used to mean the
# opposite of what it said.
status, payload = call(A.api_content, {"keep_branding": "false"})
check("a string keep_branding is refused", status == 400, str(status))
check("the refusal names the field", "keep_branding" in payload.get("error", ""),
      payload.get("error", ""))
check("and the file keeps the real value", on_disk().get("keep_branding") is False,
      str(on_disk().get("keep_branding")))

print("=== brand: name, about, and the three image paths ===")
status, payload = call(A.api_content, {"brand": {
    "server_name": "  brand-pass  ",
    "server_description": "about the guild",
    "server_icon_path": "C:/icons/icon.png",
    "server_banner_path": "C:/icons/banner.jpg",
    "server_splash_path": "",
}})
brand = payload.get("content", {}).get("brand", {}) if isinstance(payload, dict) else {}
check("POST /api/content brand is 200", status == 200, f"{status} {payload}")
check("the name is trimmed and echoed", brand.get("server_name") == "brand-pass", str(brand))
check("the about text is echoed", brand.get("server_description") == "about the guild", str(brand))
check("the icon path is echoed", brand.get("server_icon_path") == "C:/icons/icon.png", str(brand))
check("the banner path is echoed", brand.get("server_banner_path") == "C:/icons/banner.jpg", str(brand))
check("an empty splash stays empty", brand.get("server_splash_path") == "", str(brand))
disk = on_disk()
check("the brand name reached the file", disk.get("server_name") == "brand-pass",
      str(disk.get("server_name")))
check("the about text reached the file", disk.get("server_description") == "about the guild",
      str(disk.get("server_description")))
check("the banner path reached the file", disk.get("server_banner_path") == "C:/icons/banner.jpg",
      str(disk.get("server_banner_path")))
status, payload = call(A.api_content, {"brand": {"server_icon_path": "C:/Windows/cmd.exe"}})
check("a non-image icon path is a 400", status == 400, f"{status} {payload}")
check("the refused path did not reach the file",
      on_disk().get("server_icon_path") == "C:/icons/icon.png", str(on_disk().get("server_icon_path")))
status, payload = call(A.api_content, {"brand": "flat"})
check("a non-object brand is a 400", status == 400, f"{status} {payload}")
status, payload = call(A.api_content, {"brand": {"server_name": "x" * 400}})
check("the name is clamped to 100", len(payload.get("content", {}).get("brand", {}).get("server_name", "")) == 100,
      str(len(payload.get("content", {}).get("brand", {}).get("server_name", ""))))
check("snapshot lists the brand paths",
      set(A.content_snapshot().get("brand", {})) == {
          "server_name", "server_description", "server_icon_path",
          "server_banner_path", "server_splash_path"},
      str(sorted(A.content_snapshot().get("brand", {}))))

print("=== brand: the apply action refuses what it cannot send ===")
# No guild on the body and none remembered: nothing to aim the PATCH at.
write_cfg({"channels": 10}, panel={"selected": []})
status, payload = call(A.api_brand, {})
check("no server picked is a 400", status == 400, f"{status} {payload}")
check("the refusal says to pick a server", "pick a server" in (payload.get("error") or ""),
      str(payload.get("error")))

# A guild but an empty brand block: the request would carry no fields at all.
status, payload = call(A.api_brand, {"guild": "1574582874718609468"})
check("an empty brand block is a 400", status == 400, f"{status} {payload}")
check("the refusal says there is nothing to apply",
      "nothing to apply" in (payload.get("error") or ""), str(payload.get("error")))

# A path that is not an image is refused before any network call happens.
write_cfg({"channels": 10}, server_icon_path="C:/Windows/System32/cmd.exe",
          panel={"selected": []})
status, payload = call(A.api_brand, {"guild": "1574582874718609468"})
check("a non-image path is a 400", status == 400, f"{status} {payload}")
check("the refusal names the image formats",
      "png, jpg, gif or webp" in (payload.get("error") or ""), str(payload.get("error")))

# A well-named path that is not on disk is skipped, not sent, and with nothing
# else to send the whole call is refused instead of producing a bare PATCH.
write_cfg({"channels": 10}, server_icon_path="C:/nope/icon.png", panel={"selected": []})
status, payload = call(A.api_brand, {"guild": "1574582874718609468"})
check("a missing file leaves nothing to apply", status == 400, f"{status} {payload}")

# A config with no bot in it cannot push anything, and says so before it looks
# at the body.
CFG.write_text(json.dumps({"omega": {"channels": 10}, "server_name": "x"}), encoding="utf-8")
status, payload = call(A.api_brand, {"guild": "1574582874718609468"})
check("no bot token is a 400", status == 400, f"{status} {payload}")
check("the refusal names the missing token",
      "no bot token" in (payload.get("error") or ""), str(payload.get("error")))
write_cfg({"channels": 10})

print("=== brand: the pull action reads before it edits ===")
write_cfg({"channels": 10}, panel={"selected": []})
check("an explicit guild wins over the remembered one",
      A.brand_guild_id({"guild": " 42 "}, {}) == "42", A.brand_guild_id({"guild": " 42 "}, {}))
# `[] or ""` read as absent, so a junk body applied the brand to the panel's
# last pick instead of being refused.
check("a list is not a guild id",
      A.guild_param([1, 2]) == "", repr(A.guild_param([1, 2])))
check("a dict is not a guild id", A.guild_param({}) == "", repr(A.guild_param({})))
check("a bool is not a guild id", A.guild_param(True) == "", repr(A.guild_param(True)))
check("an int is a guild id", A.guild_param(42) == "42", repr(A.guild_param(42)))
check("a junk guild does not fall back to the remembered one",
      A.brand_guild_id({"guild": []}, {}) != "42", A.brand_guild_id({"guild": []}, {}))
status, payload = call(A.api_brand, {"guild": []})
check("a junk guild is a 400, not an edit of the last pick", status == 400, str(status))
check("the refusal is about the id", "server id" in (payload.get("error") or ""),
      str(payload.get("error")))

# The PATCH was accepted; the read-back behind it is what failed. "dropped"
# there is a lie the operator acts on by sending the field again.
sent = {"name": "n", "description": "d"}
unread = A.brand_fields(sent, {}, False, {})
check("a failed read-back is not a dropped field",
      set(unread.values()) == {"sent, not read back"}, str(unread))
landed = A.brand_fields(sent, {"name": "n", "description": "d"}, True, {})
check("a good read-back still says landed", set(landed.values()) == {"landed"}, str(landed))
check("a field the guild did not take is dropped",
      A.brand_fields({"name": "n"}, {"name": "other"}, True, {})["name"] == "dropped", "")
check("a skipped field keeps its reason",
      A.brand_fields({"icon": "x"}, {}, True, {"icon": "rate limited, retry in 40s"})["icon"]
      == "skipped (rate limited, retry in 40s)", "")
check("a cleared about text lands on an empty description",
      A.brand_fields({"description": ""}, {"description": None}, True, {})["description"] == "landed", "")

switches = A.settings_fields({"verification_level": 2, "afk_timeout": 300},
                             {"verification_level": 2, "afk_timeout": 60})
check("a switch that matches is landed", switches["verification_level"] == "landed", str(switches))
check("a switch that changed is dropped", switches["afk_timeout"] == "dropped", str(switches))
check("a key Discord does not send back is not a refusal",
      A.settings_fields({"filter": 0}, {})["filter"] == "not reported", "")
# A 429 on the guild PATCH is almost always the image bucket. The text still
# has to go out, so the split has to keep exactly the two text fields.
full = {"name": "n", "description": "d", "icon": "data:x", "banner": "data:y"}
check("the text-only retry keeps name and about",
      set(A.split_text_payload(full)) == {"name", "description"}, str(A.split_text_payload(full)))
check("a payload with no text leaves nothing to retry",
      A.split_text_payload({"icon": "data:x"}) == {}, str(A.split_text_payload({"icon": "data:x"})))
# A cleared about text has to be sent as a clear, not skipped. A cleared name is
# never sent, because Discord refuses an empty guild name.
check("a blank description is sent so it can clear",
      A.brand_text_payload({"server_name": "n", "server_description": ""}) ==
      {"name": "n", "description": ""},
      str(A.brand_text_payload({"server_name": "n", "server_description": ""})))
check("a blank name is never sent",
      A.brand_text_payload({"server_name": "  "}) == {},
      str(A.brand_text_payload({"server_name": "  "})))
status, payload = call(A.api_brand_pull, {})
check("pulling with no server picked is a 400", status == 400, f"{status} {payload}")
check("the pull refusal says to pick a server",
      "pick a server" in (payload.get("error") or ""), str(payload.get("error")))
CFG.write_text(json.dumps({"omega": {"channels": 10}}), encoding="utf-8")
status, payload = call(A.api_brand_pull, {})
check("pulling with no bot token is a 400", status == 400, f"{status} {payload}")
check("the pull refusal names the missing token",
      "no bot token" in (payload.get("error") or ""), str(payload.get("error")))
write_cfg({"channels": 10})

print("=== a server id that is not an id never reaches Discord ===")
# The brand routes and the preview all interpolate the id into a Discord URL.
# A word there used to become a real request and a 502 that blamed the network
# for the panel's own bad input.
status, payload = call(A.api_brand, {"guild": "abc"})
check("applying a brand to a word is a 400", status == 400, f"{status} {payload}")
check("the brand refusal names the id",
      "not a discord id" in (payload.get("error") or ""), str(payload.get("error")))
status, payload = call(A.api_brand_pull, {}, query={"guild": "abc"}, method="GET")
check("pulling a word is a 400", status == 400, f"{status} {payload}")
check("the pull refusal names the id",
      "not a discord id" in (payload.get("error") or ""), str(payload.get("error")))
status, payload = call(A.api_preview, {"guild": "abc"})
check("previewing into a word is a 400", status == 400, f"{status} {payload}")
check("the preview refusal names the id",
      "not a discord id" in (payload.get("error") or ""), str(payload.get("error")))

print("=== preview: one rate-limit window is not a broken preview ===")
# Discord answers 429 with retry_after. Preview used to pass that straight to
# the panel, so a window a read-back had just opened made the whole route read
# as broken. discord_get retries once inside a capped wait.


class _Resp:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False


class _Session:
    def __init__(self, rows):
        self.rows = list(rows)
        self.hits = 0

    def get(self, _url):
        self.hits += 1
        return self.rows.pop(0)


fake = _Session([_Resp(429, {"retry_after": 0.2}), _Resp(200, [{"id": "1"}])])
status, payload = asyncio.run(A.discord_get(fake, "https://x/guilds"))
check("a short 429 is retried, not reported", status == 200, f"{status} {payload}")
check("the retry actually made a second request", fake.hits == 2, str(fake.hits))

fake = _Session([_Resp(500, None)])
status, _ = asyncio.run(A.discord_get(fake, "https://x/guilds"))
check("a 500 is reported without a retry", status == 500 and fake.hits == 1, str(fake.hits))

fake = _Session([_Resp(429, {"retry_after": 0.2}), _Resp(429, {"retry_after": 0.2})])
status, _ = asyncio.run(A.discord_get(fake, "https://x/guilds"))
check("a window that stays shut is still reported", status == 429, str(status))
check("it stops after one retry", fake.hits == 2, str(fake.hits))

fake = _Session([_Resp(429, {"retry_after": "lots"}), _Resp(200, [])])
status, _ = asyncio.run(A.discord_get(fake, "https://x/guilds"))
check("a junk retry_after still retries", status == 200, str(status))

print("=== a 429 body is never shipped as Infinity ===")
# json.dumps(inf) writes Infinity, which Python reads back and the browser
# refuses — one tight bucket would blank the panel. A body that is not an
# object and a string wait used to raise out of the route.
import brand as B  # noqa: E402

for label, text, want in (
    ("a string wait", '{"retry_after": "lots"}', 0.0),
    ("a list body", '[{"retry_after": 5}]', 0.0),
    ("html instead of json", "<html>429</html>", 0.0),
    ("an infinite wait", '{"retry_after": 1e400}', A.RETRY_WAIT_MAX),
    ("a negative wait", '{"retry_after": -30}', 0.0),
    ("a real wait", '{"retry_after": 2.5}', 2.5),
    ("a numeric string", '{"retry_after": "4"}', 4.0),
):
    got = A._retry_wait(text)
    check(f"{label} reads as {want}", got == want, str(got))
check("the ceiling is finite", __import__("math").isfinite(A._retry_wait('{"retry_after": 1e400}')))
check("a body with no number is a zero wait", A._retry_wait("{}") == 0.0)
check("brand's reader agrees on junk", B.retry_wait({"retry_after": "lots"}) == 0.0)
check("brand's reader agrees on infinity", B.retry_wait({"retry_after": float("inf")}) == 0.0)
check("brand's reader keeps a short wait", B.retry_wait({"retry_after": 4}) == 4.0)
check("brand's reader survives a list body", B.retry_wait([1, 2]) == 0.0)
check("a non-object body reads as an error object", isinstance(B._object(["x"]), dict))

saved_state = A.STATE["data"]
try:
    A.STATE["data"] = {"guilds": [{"id": 555, "name": "bench"}, {"id": 666, "name": "spare"}]}
    check("the cached inventory answers with the first server",
          A.cached_guild() == ("555", "bench"), str(A.cached_guild()))
    A.STATE["data"] = {"guilds": [{"name": "no id"}, {"id": 777}]}
    check("a row with no id is skipped", A.cached_guild() == ("777", ""), str(A.cached_guild()))
    for empty in (None, {}, {"guilds": []}, {"guilds": "junk"}, {"guilds": [None, "x"]}):
        A.STATE["data"] = empty
        check(f"cached_guild survives {str(empty)[:20]}", A.cached_guild() is None,
              str(A.cached_guild()))
finally:
    A.STATE["data"] = saved_state


print("=== settings: the guild switches and their limits ===")
ok, problem = A.clean_guild_settings({"verification_level": 2, "afk_timeout": 300})
check("a valid settings block passes", problem == "", problem)
check("only the fields sent come back", set(ok) == {"verification_level", "afk_timeout"}, str(ok))
_, problem = A.clean_guild_settings({"verification_level": 9})
check("an out-of-range level is refused", "verification_level must be 0-4" in problem, problem)
_, problem = A.clean_guild_settings({"afk_timeout": 120})
check("an off-list afk is refused", "afk_timeout must be one of" in problem, problem)
_, problem = A.clean_guild_settings({"preferred_locale": "english please"})
check("a bad locale is refused", "preferred_locale must look like" in problem, problem)
_, problem = A.clean_guild_settings("flat")
check("a non-object settings block is refused", "must be an object" in problem, problem)
ok, problem = A.clean_guild_settings({"preferred_locale": "en-GB", "default_notifications": "1"})
check("a numeric string is accepted", ok.get("default_notifications") == 1, str(ok))

# The handler refuses before the network: no bot, no guild, no settings, a bad
# value. Each one has to name the reason.
write_cfg({"channels": 10}, panel={"selected": []})
CFG.write_text(json.dumps({"omega": {"channels": 10}}), encoding="utf-8")
status, payload = call(A.api_guild_settings, {}, method="GET")
check("settings with no bot token is a 400", status == 400, f"{status} {payload}")
check("the settings refusal names the token",
      "no bot token" in (payload.get("error") or ""), str(payload.get("error")))
CFG.write_text(json.dumps({"omega": {"channels": 10}, "bots": [{"token": "x", "label": "b1"}]}),
               encoding="utf-8")
status, payload = call(A.api_guild_settings, {}, method="GET")
check("settings with no server picked is a 400", status == 400, f"{status} {payload}")
check("the settings refusal says to pick a server",
      "pick a server" in (payload.get("error") or ""), str(payload.get("error")))
REAL_GUILD = "1576774477264457858"
status, payload = call(A.api_guild_settings, {"guild": REAL_GUILD, "settings": {}})
check("an empty settings block is a 400", status == 400, f"{status} {payload}")
check("an empty settings block names itself",
      "nothing to change" in (payload.get("error") or ""), str(payload.get("error")))
status, payload = call(A.api_guild_settings,
                       {"guild": REAL_GUILD, "settings": {"verification_level": 9}})
check("a bad level is a 400 from the handler", status == 400, f"{status} {payload}")

# A junk id used to spend a real API call and then report ok:true "read only"
# for a server that does not exist.
print("=== a server id that is not a snowflake never reaches discord ===")
check("a real id passes", A.guild_id_ok("1576774477264457858"), "")
check("a short number is refused", not A.guild_id_ok("42"), "")
check("a word is refused", not A.guild_id_ok("abc"), "")
check("a dict repr is refused", not A.guild_id_ok("{'id': '1'}"), "")
check("blank is refused", not A.guild_id_ok(""), "")
status, payload = call(A.api_guild_settings, {"guild": "abc", "settings": {"verification_level": 2}})
check("junk on POST is a 400", status == 400, f"{status} {payload}")
check("the junk refusal names the id",
      "not a discord id" in (payload.get("error") or ""), str(payload.get("error")))


class _ConsumedReq(Req):
    """A POST whose payload the guard already read: can_read_body is False."""

    can_read_body = False


res = asyncio.run(A.api_guild_settings(_ConsumedReq({"guild": REAL_GUILD, "settings": {}})))
payload = json.loads(res.text)
check("guild settings still reads a body the guard consumed",
      res.status == 400 and "nothing to change" in (payload.get("error") or ""),
      f"{res.status} {payload}")
write_cfg({"channels": 10})

print("=== preview: the placeholders a real run would expand ===")
line = A.preview_render("nuked {i} / {n} / {rand} / {date} {time} {unix}")
check("no placeholder survives a preview", "{" not in line, line)
check("the send number is 1 and the next is 2", line.startswith("nuked 1 / 2 /"), line)
check("the random slot is four digits", line.split(" / ")[2].isdigit()
      and len(line.split(" / ")[2]) == 4, line)
stamp = line.split(" / ")[-1]
check("the date is a real date", len(stamp.split(" ")[0]) == 10, stamp)
check("the unix stamp is seconds", stamp.split(" ")[-1].isdigit()
      and len(stamp.split(" ")[-1]) == 10, stamp)

print("=== media: upload, list, delete ===")
for leftover in A.media_dir().glob("*") if A.media_dir().is_dir() else []:
    leftover.unlink()

status, payload = call(A.api_media, method="GET")
check("GET /api/media starts empty", status == 200 and payload["files"] == [], str(payload))

raw_png = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
status, payload = call(A.api_media, query={"name": "shot.png"}, raw=raw_png)
check("a png lands", status == 200 and payload["name"] == "shot.png", f"{status} {payload}")
check("the bytes are on disk", (A.media_dir() / "shot.png").read_bytes() == raw_png)
check("the listing reports it",
      any(row["name"] == "shot.png" and row["size"] == len(raw_png) for row in payload["files"]),
      str(payload.get("files")))

status, payload = call(A.api_media, query={"name": "payload.exe"}, raw=b"MZ")
check("an exe is refused", status == 400, str(status))
status, payload = call(A.api_media, query={"name": "empty.png"}, raw=b"")
check("empty bytes are refused", status == 400, str(status))
status, payload = call(A.api_media, query={"name": "huge.png"}, raw=b"\x00" * (A.MEDIA_MAX_BYTES + 1))
check("over the cap is a 413", status == 413, str(status))
check("nothing was written for the refused uploads",
      sorted(path.name for path in A.media_dir().iterdir()) == ["shot.png"],
      str(sorted(path.name for path in A.media_dir().iterdir())))

status, payload = call(A.api_media, method="DELETE", query={"name": "shot.exe"})
check("a non-media name cannot delete", status == 400, str(status))
status, payload = call(A.api_media, method="DELETE", query={"name": "ghost.png"})
check("a missing file is a 404", status == 404, str(status))
# A path is reduced to its basename, so "..\" can never leave the media dir —
# and what it names is still a file inside it.
status, payload = call(A.api_media, method="DELETE", query={"name": "../shot.png"})
check("a path is reduced to the basename", status == 200, str(status))
check("delete removes it", status == 200 and payload["files"] == [], str(payload))
check("the folder is empty again",
      not A.media_dir().is_dir() or not list(A.media_dir().iterdir()))

# Windows refuses to unlink a file another process has open — the preview
# player, an editor, a scanner mid-scan. That used to be a 500 with a traceback;
# it is a 409 the operator can act on.
print("=== a file another program holds open is a 409, not a 500 ===")
locked = A.media_dir() / "locked.png"
locked.parent.mkdir(parents=True, exist_ok=True)
locked.write_bytes(raw_png)
handle = open(locked, "rb")
try:
    status, payload = call(A.api_media, method="DELETE", query={"name": "locked.png"})
finally:
    handle.close()
if os.name == "nt":
    check("a locked file is a 409", status == 409, str(status))
    check("the refusal names the file", "locked.png" in payload.get("error", ""),
          payload.get("error", ""))
    check("it is still on disk", locked.is_file())
else:
    check("a locked file is still handled", status in (200, 409), str(status))
status, payload = call(A.api_media, method="DELETE", query={"name": "locked.png"})
check("and it deletes once the handle closes", status == 200, str(status))

# The write goes through <name>.part and is renamed over the target. A failed
# rename used to leave that temp file behind — invisible to media_files(), but
# real disk the pool never accounted for.
print("=== a failed write leaves no .part behind ===")
real_replace = A.os.replace


def refuse_replace(src, dst):
    raise OSError(28, "No space left on device")


A.os.replace = refuse_replace
try:
    status, payload = call(A.api_media, query={"name": "full.png"}, raw=raw_png)
finally:
    A.os.replace = real_replace
check("a failed write is a 500 with a reason",
      status == 500 and "space" in payload.get("error", "").lower(),
      f"{status} {payload.get('error')}")
check("no .part file survives it", not list(A.media_dir().glob("*.part")),
      str([p.name for p in A.media_dir().glob("*.part")]))
check("and nothing half-written is listed",
      not any(row["name"] == "full.png" for row in (call(A.api_media, method="GET")[1].get("files") or [])),
      str(call(A.api_media, method="GET")[1].get("files")))

status, payload = call(A.api_media, method="GET")
check("GET lists the refs too", "refs" in payload, str(payload))

print("=== grabbing a remote file onto disk ===")
import media as _media_engine

grabbed: list[str] = []


async def fake_load_ref(session, ref):
    grabbed.append(ref)
    if "bad" in ref:
        return None
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "grabbed.png"


original_load_ref = _media_engine.load_ref
_media_engine.load_ref = fake_load_ref
try:
    status, payload = call(A.api_media_fetch, {"urls": ["https://x.test/a.png", "https://x.test/bad.png"]})
    check("a grab with one good URL is 200", status == 200, f"{status} {payload}")
    check("the good one is stored", [row["name"] for row in payload.get("stored") or []] == ["grabbed.png"],
          str(payload.get("stored")))
    check("the bad one is reported, not fatal",
          [row["url"] for row in payload.get("failed") or []] == ["https://x.test/bad.png"],
          str(payload.get("failed")))
    check("the bytes are on disk", (A.media_dir() / "grabbed.png").read_bytes().startswith(b"\x89PNG"))
    check("both refs were routed to the loader", grabbed == ["https://x.test/a.png", "https://x.test/bad.png"],
          str(grabbed))

    status, payload = call(A.api_media_fetch, {"urls": ["file:///C:/Windows/win.ini"]})
    check("a file:// ref is a 400", status == 400, str(status))
    status, payload = call(A.api_media_fetch, {})
    check("no URL is a 400", status == 400, str(status))
    status, payload = call(A.api_media_fetch, {"urls": [f"https://x.test/{i}.png" for i in range(11)]})
    check("eleven URLs is a 400", status == 400, str(status))
    check("a refused grab wrote nothing else",
          sorted(path.name for path in A.media_dir().iterdir()) == ["grabbed.png"],
          str(sorted(path.name for path in A.media_dir().iterdir())))
finally:
    _media_engine.load_ref = original_load_ref

print("=== the bytes behind a chip ===")
import aiohttp.web as _web
from aiohttp import web as _webr

blob = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
status, _ = call(A.api_media, query={"name": "chip.png"}, raw=blob)
check("a file to serve", status == 200, str(status))


def raw(name):
    return asyncio.run(A.api_media_raw(Req(query={"name": name}, method="GET")))


response = raw("chip.png")
check("a pooled file is a file response", isinstance(response, _webr.FileResponse),
      str(type(response)))
from pathlib import Path as _Path

served = _Path(str(getattr(response, "_path", "")))
check("it points at the file in the media dir",
      served.name == "chip.png" and served.parent == A.media_dir(),
      f"{served.name} in {served.parent}")
check("it refuses to be sniffed",
      getattr(response, "headers", {}).get("X-Content-Type-Options") == "nosniff",
      str(dict(getattr(response, "headers", {}))))
check("no-store on every read",
      getattr(response, "headers", {}).get("Cache-Control") == "no-store")

check("an exe is refused", raw("evil.exe").status == 400)
check("a traversal is refused by name",
      raw("../config.json").status in (400, 404), str(raw("../config.json").status))
check("a ghost is a 404", raw("ghost.png").status == 404)

print("=== GET /api/modules paints the whole catalogue ===")
# Two ways into a guild, one list: an operator session sees what it manages, a
# bot token sees what it was invited to. A bot-only guild used to be invisible,
# which made the panel unusable for anyone holding nothing but a token.
A.STATE["data"] = {
    "accounts": {"op": {"manageable": [
        {"id": "111111111111111111", "name": "operator guild", "approximate_member_count": 50},
    ]}},
    "bots": {
        "b1": {"guild_ids": {"111111111111111111", "222222222222222222"},
               "guilds": [{"id": "222222222222222222", "name": "bot only"}]},
        "b2": {"guild_ids": {"111111111111111111"}, "guilds": []},
    },
}
status, payload = call(A.api_modules, {}, method="GET")
check("200", status == 200, str(status))
check("ten modules", len(payload["modules"]) == 10, str(len(payload["modules"])))
check("the original names came through",
      [row["name"] for row in payload["modules"]]
      == ["Nuke", "Super Nuke", "Loop", "Total Purge", "Silent Ban",
          "Chaos Mode", "Mass DM", "Webhook Spam", "Clean Exit", "Omega"],
      str([row["name"] for row in payload["modules"]]))
check("no script path leaks to the panel",
      all("script" not in row for row in payload["modules"]))
check("the roster is named", [bot["key"] for bot in payload["bots"]] == ["b1", "b2", "b3", "b4"],
      str([bot["key"] for bot in payload["bots"]]))
rows = {row["id"]: row for row in payload["guilds"]}
OPGUILD = "111111111111111111"
BOTGUILD = "222222222222222222"
check("the operator guild is there", OPGUILD in rows, str(sorted(rows)))
check("the bot-only guild is there too", BOTGUILD in rows, str(sorted(rows)))
check("the bot-only guild is marked as such", rows[BOTGUILD]["operator"] is False,
      str(rows[BOTGUILD]))
check("presence is per bot",
      rows[OPGUILD]["bots"]["b1"] is True and rows[OPGUILD]["bots"]["b2"] is True,
      str(rows[OPGUILD]["bots"]))
check("a bot outside a guild reads false",
      rows[BOTGUILD]["bots"]["b2"] is False, str(rows[BOTGUILD]["bots"]))
check("the panel is not busy", payload["busy"] is False, str(payload["busy"]))

print("=== GET /api/modules survives a fleet that cannot be read ===")
saved_state = A.STATE["data"]
saved_hydrate = A.hydrate


async def _dead_hydrate(force=False):
    raise RuntimeError("token revoked")


A.STATE["data"] = None
A.hydrate = _dead_hydrate
try:
    status, payload = call(A.api_modules, {}, method="GET")
    check("200 even when hydrate dies", status == 200, str(status))
    check("the catalogue still paints", len(payload["modules"]) == 10, str(len(payload["modules"])))
    check("no servers is an empty list, not an error", payload["guilds"] == [], str(payload["guilds"]))
finally:
    A.hydrate = saved_hydrate
    A.STATE["data"] = saved_state

print("=== POST /api/module refuses what it cannot scope ===")
status, payload = call(A.api_module, {"module": "nonsense"})
check("an unknown module is a 400", status == 400, str(status))
check("the error names it", "nonsense" in payload.get("error", ""), payload.get("error", ""))
check("the known keys come back", payload.get("known") == A.module_catalogue.ORDER,
      str(payload.get("known")))

status, payload = call(A.api_module, {"module": "nuke"})
check("no target is a 400", status == 400, str(status))
check("the error says how to mean every server",
      "all" in payload.get("error", ""), payload.get("error", ""))

status, payload = call(A.api_module, {"module": "nuke", "guild": "111111111111111111", "values": ["x"]})
check("values that are not an object are a 400", status == 400, str(status))

status, payload = call(A.api_module, {"module": "nuke", "guild": "111111111111111111", "bots": "b1"})
check("a bots value that is not a list is a 400", status == 400, str(status))
check("the error names the list", payload.get("error") == "bots must be a list", payload.get("error", ""))
status, payload = call(A.api_module, {"module": "nuke", "all": "false"})
check("a string all flag is a 400, not a fleet run", status == 400, str(status))

status, payload = call(A.api_module, {"module": "super_nuke", "guild": "111111111111111111", "values": {"bogus": 1}})
check("an unknown field is a 400", status == 400, str(status))
check("the field is named", "bogus" in payload.get("error", ""), payload.get("error", ""))

status, payload = call(A.api_module, {"module": "super_nuke", "guild": "111111111111111111", "values": {"channels": "lots"}})
check("a non-numeric field is a 400", status == 400, str(status))

print("=== POST /api/module spawns the launcher, not the module ===")
module_calls: list[dict] = []


async def fake_module_spawn(argv, kind, env_extra=None):
    module_calls.append({"argv": argv, "kind": kind, "env": env_extra})
    return {"ok": True, "pid": 5151}


real_spawn = A.spawn
A.spawn = fake_module_spawn
try:
    status, payload = call(A.api_module, {
        "module": "super_nuke", "bots": ["b1", "b2"], "guild": "111111111111111111",
        "values": {"channels": 120}, "dry_run": True,
    })
    check("200", status == 200, str(status))
    check("the reply names the module", payload.get("module") == "Super Nuke", str(payload))
    argv = module_calls[0]["argv"] if module_calls else []
    check("the child is the launcher", any(str(part).endswith("run_module.py") for part in argv), str(argv))
    check("the module key is passed", argv[argv.index("--module") + 1] == "super_nuke", str(argv))
    check("the bots are passed as keys", argv[argv.index("--bots") + 1] == "b1,b2", str(argv))
    check("the guild is passed", argv[argv.index("--guild") + 1] == "111111111111111111",
          str(argv))
    check("the edited value is passed as a set", "channels=120" in argv, str(argv))
    check("dry run is passed through", "--dry-run" in argv, str(argv))
    check("one child for the whole fleet", len(module_calls) == 1, str(len(module_calls)))

    # Same rule: a module marked dry must never run live on a truthy string.
    for junk in ("false", "no", 1, [], None):
        module_calls.clear()
        status, payload = call(A.api_module, {
            "module": "super_nuke", "guild": "111111111111111111",
            "bots": ["b1"], "dry_run": junk,
        })
        check(f"module dry_run {junk!r} is a 400", status == 400, str(status))
        check(f"module dry_run {junk!r} names the flag",
              payload.get("error") == "dry_run must be true or false", payload.get("error", ""))
        check(f"module dry_run {junk!r} spawns nothing", not module_calls, str(module_calls))

    module_calls.clear()
    status, payload = call(A.api_module, {
        "module": "super_nuke", "guild": "111111111111111111",
        "bots": ["b1"], "dry_run": False,
    })
    check("an explicit false runs the module live", status == 200, str(status))
    check("and the argv carries no dry flag",
          "--dry-run" not in (module_calls[0]["argv"] if module_calls else ""), str(module_calls))

    module_calls.clear()
    status, payload = call(A.api_module, {"module": "silent", "all": True, "bots": ["b2"]})
    check("a fleet-wide run is allowed", status == 200, str(status))
    argv = module_calls[0]["argv"] if module_calls else []
    check("no guild flag when every server was meant", "--guild" not in argv, str(argv))
    check("a fleet-wide run needs no --set", "--set" not in argv, str(argv))

    module_calls.clear()
    status, payload = call(A.api_module, {"module": "loop", "guild": "111111111111111111", "bots": ["b1", "b9"]})
    check("a stale bot key does not fail the run", status == 200, str(status))
    check("the stale key is reported", payload.get("skipped") == ["b9"], str(payload))
    argv = module_calls[0]["argv"] if module_calls else []
    check("only the live key is passed", argv[argv.index("--bots") + 1] == "b1", str(argv))

    # Every key unknown used to fall through to "run the whole fleet", so a typo
    # in the grid widened the blast radius instead of being refused.
    module_calls.clear()
    status, payload = call(A.api_module, {"module": "silent", "guild": "111111111111111111", "bots": ["b9"]})
    check("a selection of only stale keys is a 400", status == 400, f"{status} {payload}")
    check("the refusal names the key", "b9" in (payload.get("error") or ""), str(payload.get("error")))
    check("nothing was spawned for it", module_calls == [], str(module_calls))

    # A text field becomes one command-line argument. Windows refuses a command
    # line past 32k, so a 40k message never reached a child — the spawn raised
    # and the route answered 500 with no clue which field did it.
    module_calls.clear()
    status, payload = call(A.api_module, {
        "module": "super_nuke", "bots": ["b1"], "guild": "111111111111111111",
        "values": {"messages": "A" * 40000}, "dry_run": True,
    })
    check("an over-long text is a 400, not a 500", status == 400, f"{status} {payload}")
    check("the refusal names the field", "messages" in (payload.get("error") or ""),
          str(payload.get("error")))
    check("nothing was spawned for it", module_calls == [], str(module_calls))
finally:
    A.spawn = real_spawn

print("=== a spawn that cannot start says so instead of raising ===")
# A missing interpreter or a command line over the OS limit raises OSError from
# create_subprocess_exec. Uncaught, the route answered 500 and the log said
# nothing about which child failed.
saved_exec = A.asyncio.create_subprocess_exec


async def _refuse_exec(*_argv, **_kwargs):
    raise OSError(206, "The filename or extension is too long")


A.asyncio.create_subprocess_exec = _refuse_exec
try:
    failed = asyncio.run(A.spawn(["definitely-not-a-real-binary.exe"], "test"))
finally:
    A.asyncio.create_subprocess_exec = saved_exec
check("the spawn reports the failure", failed.get("ok") is False, str(failed))
check("the message says what went wrong", "could not start" in (failed.get("error") or ""),
      str(failed))
check("the run slot stays free", A.RUN["proc"] is None, str(A.RUN["proc"]))
check("no half-open row was written", A.read_history() == [] or
      all(row.get("code") is not None for row in A.read_history()),
      str(A.read_history()[:1]))

print("=== POST /api/bots: a token is a way in on its own ===")
saved_probe = A.deploy.probe_account


async def _stub_probe(token, label="bot"):
    _stub_probe.token = token
    if token == "user-token":
        return {"ok": True, "label": label, "me": {"id": "9", "bot": False}, "guilds": [], "manageable": []}
    if token == "dead-token":
        return {"ok": False, "error": "401: Unauthorized", "me": {}, "guilds": [], "manageable": []}
    return {
        "ok": True,
        "label": "pasted bot",
        "me": {"id": "555", "bot": True},
        "guilds": [{"id": "222222222222222222"}],
        "manageable": [{"id": "222222222222222222"}],
    }


async def _stub_bot_hydrate(force=False):
    return {"guilds": []}


A.deploy.probe_account = _stub_probe
A.hydrate = _stub_bot_hydrate
try:
    status, payload = call(A.api_bots, {"action": "add", "token": 7})
    check("a non-string token is a 400", status == 400, str(status))
    check("the reason names the type", payload.get("error") == "token must be a string", payload.get("error", ""))

    status, payload = call(A.api_bots, {"action": "add", "token": "   "})
    check("an empty token is a 400", status == 400, str(status))

    status, payload = call(A.api_bots, {"action": "add", "token": "dead-token"})
    check("a rejected token is a 400", status == 400, str(status))
    check("the error is Discord's", "Unauthorized" in payload.get("error", ""), payload.get("error", ""))

    status, payload = call(A.api_bots, {"action": "add", "token": "user-token"})
    check("a user token is a 400", status == 400, str(status))
    check("the reason says why", "user token" in payload.get("error", ""), payload.get("error", ""))

    status, payload = call(A.api_bots, {"action": "add", "token": "fresh-bot-token"})
    check("200", status == 200, str(status))
    check("the bot was identified", payload.get("name") == "pasted bot", str(payload))
    check("the invite url is an oauth2 authorize link",
          payload.get("invite", "").startswith("https://discord.com/oauth2/authorize?client_id=555"),
          payload.get("invite", ""))
    check("the invite asks for the bot scope", "scope=bot" in payload.get("invite", ""),
          payload.get("invite", ""))
    check("the invite asks for administrator", payload.get("invite", "").endswith("permissions=8"),
          payload.get("invite", ""))
    stored = [bot for bot in on_disk()["bots"] if bot.get("token") == "fresh-bot-token"]
    check("the token reached config.json", len(stored) == 1, str(on_disk()["bots"]))
    check("the app id was written with it",
          stored and stored[0].get("application_id") == "555", str(stored))

    status, payload = call(A.api_bots, {"action": "add", "token": "fresh-bot-token"})
    check("the same token twice is a 409", status == 409, str(status))

    status, payload = call(A.api_bots, {"action": "invite", "key": "b5"})
    check("invite answers for the new key", status == 200, str(status))
    check("invite reuses the stored app id", payload.get("app_id") == "555", str(payload))

    status, payload = call(A.api_bots, {"action": "invite", "key": "b9"})
    check("invite for a ghost key is a 404", status == 404, str(status))

    status, payload = call(A.api_bots, {"action": "probe", "key": "b1"})
    check("probe answers", status == 200, str(status))
    check("probe counts the servers it is in", payload.get("guilds") == 1, str(payload))
    check("probe counts the manageable ones", payload.get("manageable") == 1, str(payload))

    status, payload = call(A.api_bots, {"action": "remove", "key": "b5"})
    check("remove answers", status == 200, str(status))
    check("remove names the bot it dropped", payload.get("removed") == "pasted bot", str(payload))
    check("the token left config.json",
          not [bot for bot in on_disk()["bots"] if bot.get("token") == "fresh-bot-token"],
          str(on_disk()["bots"]))

    status, payload = call(A.api_bots, {"action": "remove", "key": "b9"})
    check("removing a ghost key is a 404", status == 404, str(status))

    status, payload = call(A.api_bots, {"action": "remove", "token": 7})
    check("a non-string token on remove is a 404, not a crash", status == 404, str(status))

    status, payload = call(A.api_bots, {"action": "levitate", "key": "b1"})
    check("an unknown action is a 400", status == 400, str(status))
finally:
    A.deploy.probe_account = saved_probe
    A.hydrate = saved_hydrate

print("=== POST /api/tokens: a pasted token is typed before it is probed ===")
A.hydrate = _stub_bot_hydrate
try:
    status, payload = call(A.api_tokens, {"action": "add", "token": 7})
    check("a non-string token is a 400", status == 400, str(status))
    check("the reason names the type", payload.get("error") == "token must be a string",
          payload.get("error", ""))
    check("nothing was saved", not [t for t in A.deploy.read_panel(A.config_path()).get("tokens") or []
                                    if t.get("token") == 7], "token 7 on disk")
    status, payload = call(A.api_tokens, {"action": "remove", "token": 7})
    check("a non-string token on remove is a 400", status == 400, str(status))
    check("the remove refusal names the type", payload.get("error") == "token must be a string",
          payload.get("error", ""))
finally:
    A.hydrate = saved_hydrate

print("=== a hand-edited config cannot take the roster down ===")
junk_cfg = {"bots": [{"token": 7, "name": 9}, {"token": "  "}, "flat", {"token": " ok ", "name": None}]}
roster = A.deploy.bot_roster(junk_cfg)
check("a numeric token is coerced, not crashed",
      [bot["token"] for bot in roster] == ["7", "ok"], str(roster))
check("every name is a string", all(isinstance(bot["name"], str) for bot in roster), str(roster))

print("=== a junk token in config.json cannot 500 the fleet routes ===")
# The same coercion the roster does has to happen in /api/bots: it compares the
# raw entries, so `token: 5` was an AttributeError out of .strip() and every
# branch that touches a token answered 500 - add, remove, invite, probe.
saved_cfg = A.read_cfg()
junk_roster = dict(saved_cfg)
junk_roster["bots"] = [{"token": 5, "name": "numeric"}, {"token": "ok-token", "name": "ok"}]
A.atomic_write_json(A.config_path(), junk_roster)
A.hydrate = _stub_bot_hydrate
try:
    status, payload = call(A.api_bots, {"action": "add", "token": "ok-token"})
    check("a numeric stored token does not 500 an add", status == 409, str(status))
    check("and the duplicate is still detected",
          payload.get("error") == "that token is already in the fleet", payload.get("error", ""))

    status, payload = call(A.api_bots, {"action": "remove", "token": "ok-token"})
    check("a numeric stored token does not 500 a remove", status == 200, str(status))
    check("the named token is the one that left", payload.get("removed") == "ok", str(payload))
    left = [bot.get("token") for bot in A.read_cfg().get("bots") or []]
    check("the numeric entry survives untouched", left == [5], str(left))

    status, payload = call(A.api_bots, {"action": "remove", "token": "5"})
    check("the numeric token is removeable by its string form", status == 200, str(status))
    check("and it is gone", A.read_cfg().get("bots") == [], str(A.read_cfg().get("bots")))
finally:
    A.atomic_write_json(A.config_path(), saved_cfg)
    A.hydrate = saved_hydrate

print("=== one profile is one directory ===")
# The panel used to answer this question three ways: NUKECORD_DATA for the
# supervisor, deploy.CONF for tokens, config_path().parent for runs/verify/
# media. In the packaged app the three agree, so nothing showed. Point
# CONFIG_PATH at another profile and the supervisor came along from the old
# one - spec, history, ping counts - which is a data leak between profiles.
profile = Path(tempfile.mkdtemp(prefix="nuke-profile-"))
saved_config_env = os.environ.get("CONFIG_PATH")
saved_data_env = os.environ.pop("NUKECORD_DATA", None)
saved_sup = A.SUP
os.environ["CONFIG_PATH"] = str(profile / "config.json")
A.SUP = None
try:
    home = A.state_home()
    check("the profile dir is the config's dir", home == profile, str(home))
    check("the supervisor lives in the profile",
          A.supervisor().path.parent == profile, str(A.supervisor().path))
    check("runs live in the profile", A.history_path().parent == profile, str(A.history_path()))
    check("verify lives in the profile", A.verify_path().parent == profile, str(A.verify_path()))
    check("media lives in the profile", A.media_dir() == profile / "media", str(A.media_dir()))
    check("the config resolves inside the profile",
          A.config_path() == profile / "config.json", str(A.config_path()))
    outside = [p for p in profile.parent.iterdir()
               if p.name == "supervisor.json" and p.stat().st_mtime > 0]
    check("nothing was written next to it", not outside, str(outside))
finally:
    A.SUP = saved_sup
    if saved_config_env is None:
        os.environ.pop("CONFIG_PATH", None)
    else:
        os.environ["CONFIG_PATH"] = saved_config_env
    if saved_data_env is not None:
        os.environ["NUKECORD_DATA"] = saved_data_env

print("=== a half-written config heals at startup ===")
# Delete config.json, press Save, and the panel used to write a file holding
# nothing but the `panel` block - no brand name, no channel budget - and never
# put the rest back, because the file existed. Startup now seeds what is absent.
heal_dir = Path(tempfile.mkdtemp(prefix="nuke-heal-"))
heal_cfg = heal_dir / "config.json"
saved_heal_env = os.environ.get("CONFIG_PATH")
os.environ["CONFIG_PATH"] = str(heal_cfg)
try:
    check("a missing config is filled", A.ensure_config() > 0, str(A.ensure_config()))
    live = json.loads(heal_cfg.read_text(encoding="utf-8"))
    check("the brand name came back", live.get("server_name") == "nuked", repr(live.get("server_name")))
    check("the channel budget came back", live.get("channel_count") == 100, str(live.get("channel_count")))
    check("the modules block came back", isinstance(live.get("modules"), dict), str(type(live.get("modules"))))
    check("the omega block came back", isinstance(live.get("omega"), dict), str(type(live.get("omega"))))
    check("a complete config is left alone", A.ensure_config() == 0, str(A.ensure_config()))

    # A partial file: the operator's own value wins, the rest is filled in.
    heal_cfg.write_text(json.dumps({"panel": {"dry_run": True}, "server_name": "mine"}),
                        encoding="utf-8")
    filled = A.ensure_config()
    live = json.loads(heal_cfg.read_text(encoding="utf-8"))
    check("only the missing keys are filled", filled > 0, str(filled))
    check("the operator's value is not overwritten", live.get("server_name") == "mine", repr(live.get("server_name")))
    check("the operator's panel block survives", live.get("panel", {}).get("dry_run") is True,
          str(live.get("panel")))
    check("the absent keys arrive", live.get("channel_count") == 100, str(live.get("channel_count")))
    check("a second pass changes nothing", A.ensure_config() == 0, str(A.ensure_config()))
finally:
    if saved_heal_env is None:
        os.environ.pop("CONFIG_PATH", None)
    else:
        os.environ["CONFIG_PATH"] = saved_heal_env

print("=== a killed panel cannot leave a run behind ===")
if sys.platform != "win32":
    print("  ..   no job objects off Windows")
else:
    import subprocess as _sp
    job = A._kill_on_close_job()
    check("the job is created once", bool(job) and A._kill_on_close_job() == job, str(job))
    sleeper = _sp.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0),
    )
    try:
        # Adopted at spawn in app.spawn(); here the child is adopted by hand so
        # the membership check runs against a process that outlives the call.
        check("a child starts outside the job", A._in_job(sleeper.pid) is False)
        check("it is adopted", A._adopt_into_job(sleeper.pid) is True)
        check("the OS agrees it is a member", A._in_job(sleeper.pid) is True)
    finally:
        sleeper.kill()
        sleeper.wait()
    # A pid that does not exist is a warn, not a traceback: this runs on every
    # spawn, including the ones that die before the adoption lands.
    check("a dead pid is refused, not crashed", A._adopt_into_job(0) is False)

print("=== the engine leaves when its window is gone ===")
check("a live pid reads as alive", A._pid_alive(os.getpid()) is True)
check("pid 0 is never alive", A._pid_alive(0) is False)
if sys.platform == "win32":
    import subprocess as _spp
    reaped = _spp.Popen([sys.executable, "-c", "pass"],
                        creationflags=getattr(_spp, "CREATE_NO_WINDOW", 0))
    reaped.wait()
    check("a reaped pid reads as dead", A._pid_alive(reaped.pid) is False)
    # The real loop, in a child so its os._exit cannot take this suite with it.
    # 999999 is a pid Windows refuses to open, which is the same answer the
    # watchdog needs after the panel has gone.
    WATCHDOG = (
        "import asyncio, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'web' / 'server')!r})\n"
        "import app\n"
        "asyncio.run(app.panel_watchdog())\n"
        "print('returned', flush=True)\n"
    )
    env = dict(os.environ, NUKECORD_PANEL_PID="999999",
               CONFIG_PATH=str(CFG), NUKECORD_DATA=str(TMP))
    started = __import__("time").time()
    child = _spp.run([sys.executable, "-c", WATCHDOG], env=env, capture_output=True,
                     text=True, timeout=40)
    waited = __import__("time").time() - started
    check("the watchdog exits instead of serving nobody", child.returncode == 0,
          f"exit {child.returncode} {child.stderr[-300:]}")
    check("it never printed a made-up line", "returned" not in child.stdout,
          child.stdout.strip())
    check("it decides on the first tick, not minutes later", waited < 20, f"{waited:.1f}s")
    # No env value, no watchdog: a dev server started by hand must not leave.
    plain = _spp.run(
        [sys.executable, "-c",
         "import asyncio, sys\n"
         f"sys.path.insert(0, {str(ROOT / 'web' / 'server')!r})\n"
         "import app\n"
         "asyncio.run(app.panel_watchdog())\n"
         "print('returned')\n"],
        env={k: v for k, v in env.items() if k != "NUKECORD_PANEL_PID"},
        capture_output=True, text=True, timeout=40)
    check("without a panel pid the watchdog stands down",
          "returned" in plain.stdout, plain.stdout.strip() + plain.stderr[-200:])
else:
    print("  ..   pid watch is Windows-only")

print("=== verify.py spends its timeout on the sweep, not per bot ===")
# The panel kills the child at VERIFY_TIMEOUT. A sweep that spent 20 s on each
# of four bots ran 80 s and came back as "timed out after 45s", naming none of
# them, so the one useful answer - which bots can see the guild - was lost.
import contextlib as _ctx  # noqa: E402
import io as _io  # noqa: E402
import time as _time  # noqa: E402
import types as _types  # noqa: E402

import verify as V  # noqa: E402

tried: list[tuple[str, float]] = []


async def _slow_probe(token, guild_id, timeout):
    tried.append((token, round(float(timeout), 1)))
    await asyncio.sleep(timeout)
    return {"error": "timed out connecting"}


saved_probe = V._probe
V._probe = _slow_probe
try:
    sweep_cfg = TMP / "verify-sweep.json"
    sweep_cfg.write_text(json.dumps({"bots": BOTS}), encoding="utf-8")
    sweep_args = _types.SimpleNamespace(
        config=str(sweep_cfg), guild="111111111111111111", bot="", json=True,
        expect_channels=None, expect_name="", expect_description="",
        expect_icon=False, expect_topics=False, expect_roles=None,
        expect_attachments=None, expect_webhook_messages=None, timeout=1.0,
    )
    started = _time.monotonic()
    with _ctx.redirect_stdout(_io.StringIO()):
        code = asyncio.run(V.run(sweep_args))
    took = _time.monotonic() - started
finally:
    V._probe = saved_probe

check("the sweep is cut at its own timeout", took < 4, f"{took:.1f}s")
check("one attempt is what the budget allows", len(tried) == 1, str(tried))
check("that attempt gets what is left, not a fixed 20s", tried and tried[0][1] <= 1.0, str(tried))
check("a read-back nobody answered is not ok", code == 1, str(code))

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
