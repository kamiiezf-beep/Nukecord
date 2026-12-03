"""The module catalogue and the launcher that runs it, driven offline.

    python tools/selftest_modules.py

Two surfaces have to agree for the Modules view to be honest: the table in
``tools/modules.py`` (what the panel paints) and ``tools/run_module.py`` (what
actually starts). This suite checks the table against the scripts on disk, then
runs the launcher for every entry in dry-run mode against a temp config — no
token is read, no child is spawned, no socket is opened.

A module that is missing its script, or a field that the launcher cannot turn
into an environment variable, is a card that lies. That is what fails here.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = ROOT / "functions"
TMP = Path(tempfile.mkdtemp(prefix="nuke-modules-"))
CFG = TMP / "config.json"

sys.path.insert(0, str(ROOT / "tools"))

import modules as catalogue  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


ORIGINAL_NAMES = [
    "Nuke", "Super Nuke", "Loop", "Total Purge", "Silent Ban",
    "Chaos Mode", "Mass DM", "Webhook Spam", "Clean Exit", "Omega",
]

print("=== the catalogue carries every original module, in order ===")
check("ten modules", len(catalogue.MODULES) == 10, str(len(catalogue.MODULES)))
check("the names are the original ones",
      [module["name"] for module in catalogue.MODULES] == ORIGINAL_NAMES,
      str([module["name"] for module in catalogue.MODULES]))
check("the keys are unique",
      len({module["key"] for module in catalogue.MODULES}) == 10,
      str([module["key"] for module in catalogue.MODULES]))
check("ORDER matches the table",
      catalogue.ORDER == [module["key"] for module in catalogue.MODULES], str(catalogue.ORDER))

print("=== every entry points at a script that exists ===")
for module in catalogue.MODULES:
    script = FUNCTIONS / module["script"]
    check(f"{module['key']} → functions/{module['script']}", script.is_file(), str(script))
    check(f"{module['key']} has a tag and a summary",
          bool(module.get("tag")) and len(module.get("summary") or "") > 20, module.get("tag", ""))
    check(f"{module['key']} says whether it is bounded",
          isinstance(module.get("bounded"), bool), str(module.get("bounded")))
    check(f"{module['key']} says it is per-bot", module.get("per_bot") is True)

print("=== the fields are complete enough to render and to export ===")
KNOWN_KINDS = {"int", "bool", "text"}
for module in catalogue.MODULES:
    envs = [field["env"] for field in module["fields"]]
    check(f"{module['key']} env names are unique", len(envs) == len(set(envs)), str(envs))
    for field in module["fields"]:
        label = f"{module['key']}.{field['key']}"
        check(f"{label} has an env name", bool(field.get("env")), str(field))
        check(f"{label} is a known kind", field.get("kind") in KNOWN_KINDS, str(field.get("kind")))
        check(f"{label} explains itself", bool(field.get("help")), str(field.get("help")))
        check(f"{label} has a default", field.get("default") is not None, str(field))
        if field.get("kind") == "int":
            low, high, default = field["min"], field["max"], field["default"]
            check(f"{label} default sits inside its bounds",
                  low <= default <= high, f"{default} not in [{low}, {high}]")
            check(f"{label} bounds are sane", low <= high, f"[{low}, {high}]")
        if field.get("kind") == "bool":
            check(f"{label} default is a bool", isinstance(field["default"], bool), str(field["default"]))

print("=== get() is forgiving about how a key is written ===")
check("exact key", catalogue.get("super_nuke")["name"] == "Super Nuke")
check("upper case", catalogue.get("SUPER_NUKE")["key"] == "super_nuke")
check("a space works too", catalogue.get("super nuke")["key"] == "super_nuke")
check("a known name is not a key", catalogue.get("Nuke")["key"] == "nuke")
check("a ghost is None", catalogue.get("nonsense") is None)
check("an empty key is None", catalogue.get("") is None)
check("None is None", catalogue.get(None) is None)
# `(key or "").strip()` raised AttributeError on a number, and `get()` is the
# first thing a launcher calls with whatever the caller typed.
check("a number is not a crash", catalogue.get(5) is None, str(catalogue.get(5)))
check("a list is not a crash", catalogue.get(["super_nuke"]) is None, str(catalogue.get(["super_nuke"])))

print("=== public() is the panel's copy, not the table itself ===")
public = catalogue.public()
check("ten public rows", len(public) == 10, str(len(public)))
check("the script path is not leaked",
      all("script" not in row for row in public), str(list(public[0])))
check("every row keeps its fields",
      [len(row["fields"]) for row in public] == [len(m["fields"]) for m in catalogue.MODULES])
public[0]["fields"].append({"key": "sneaky"})
check("editing the copy leaves the table alone",
      catalogue.MODULES[0]["fields"] == [], str(catalogue.MODULES[0]["fields"]))
check("phases is a bool on every row",
      all(isinstance(row["phases"], bool) for row in public))
check("only omega declares phases",
      [row["key"] for row in public if row["phases"]] == ["omega"],
      str([row["key"] for row in public if row["phases"]]))

print("=== env_for turns a card into environment ===")
super_nuke = catalogue.get("super_nuke")
env = catalogue.env_for(super_nuke, {})
check("defaults are exported when nothing was typed",
      env["SN_CHANNELS"] == "250" and env["SN_SECONDS"] == "60", str(env))
check("the text field falls back to its default",
      env["BOT_MESSAGES"] == "@everyone @here NUKE", str(env.get("BOT_MESSAGES")))
env = catalogue.env_for(super_nuke, {"channels": 9000, "seconds": -4})
check("an int above the cap is pinned", env["SN_CHANNELS"] == "500", env["SN_CHANNELS"])
check("an int below the floor is pinned", env["SN_SECONDS"] == "0", env["SN_SECONDS"])
env = catalogue.env_for(super_nuke, {"channels": "12"})
check("a numeric string is accepted", env["SN_CHANNELS"] == "12", env["SN_CHANNELS"])
try:
    catalogue.env_for(super_nuke, {"channels": "lots"})
    check("a non-number raises", False, "no exception")
except ValueError as exc:
    check("a non-number raises", "not a number" in str(exc), str(exc))
try:
    catalogue.env_for(super_nuke, {"channels": 10, "bogus": 1})
    check("an unknown field raises", False, "no exception")
except ValueError as exc:
    check("an unknown field raises", "unknown field" in str(exc), str(exc))
# A text field becomes a command-line argument; Windows refuses a command line
# past 32k, so a value that long never reached a child — the spawn raised and
# the panel answered 500. It is a named refusal now.
env = catalogue.env_for(super_nuke, {"messages": "A" * catalogue.TEXT_MAX})
check("a text value at the limit is accepted", env["BOT_MESSAGES"] == "A" * catalogue.TEXT_MAX,
      str(len(env.get("BOT_MESSAGES") or "")))
try:
    catalogue.env_for(super_nuke, {"messages": "A" * (catalogue.TEXT_MAX + 1)})
    check("an over-long text raises", False, "no exception")
except ValueError as exc:
    check("an over-long text raises", "the limit is" in str(exc), str(exc))
    check("the refusal names the field", str(exc).startswith("messages:"), str(exc))

omega = catalogue.get("omega")
check("a bool default exports as 1", catalogue.env_for(omega, {})["OMEGA_ONESHOT"] == "1",
      str(catalogue.env_for(omega, {})))
for value, want in [(False, "0"), ("off", "0"), ("yes", "1"), (0, "0"), (True, "1")]:
    got = catalogue.env_for(omega, {"oneshot": value})["OMEGA_ONESHOT"]
    check(f"oneshot {value!r} exports {want}", got == want, got)

check("field_by_env finds the field", catalogue.field_by_env(super_nuke, "SN_CHANNELS")["key"] == "channels")
check("field_by_env on a ghost is None", catalogue.field_by_env(super_nuke, "NOPE") is None)
check("a module with no fields exports nothing", catalogue.env_for(catalogue.get("silent"), {}) == {})

print("=== the launcher: dry run for every module ===")
CFG.write_text(json.dumps({"bots": [
    {"name": "one", "token": "token-one", "application_id": "111"},
    {"name": "two", "token": "token-two", "application_id": "222"},
]}), encoding="utf-8")


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-u", str(ROOT / "tools" / "run_module.py"),
         "--config", str(CFG), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
    )


for module in catalogue.MODULES:
    done = run("--module", module["key"], "--dry-run")
    out = (done.stdout or "") + (done.stderr or "")
    check(f"{module['key']} dry run exits 0", done.returncode == 0, out.strip()[-300:])
    check(f"{module['key']} names itself", module["name"] in out, out.strip()[-200:])
    check(f"{module['key']} plans one child per bot",
          "would run [b1]" in out and "would run [b2]" in out, out.strip()[-300:])
    check(f"{module['key']} scopes to every guild by default",
          "GUILD_IDS=(all)" in out, out.strip()[-200:])

print("=== the launcher: scope, bots and field values reach the child ===")
done = run("--module", "super_nuke", "--bots", "b2", "--guild", "123", "--set", "channels=120", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("one bot was planned", "would run [b2]" in out and "would run [b1]" not in out, out.strip()[-300:])
check("the guild is named as a scope", "1 guild(s)" in out, out.strip()[-300:])
check("GUILD_IDS carries the id", "GUILD_IDS=123" in out, out.strip()[-300:])
check("the edited value is exported", "SN_CHANNELS=120" in out, out.strip()[-300:])
check("the bot index is per child", "BOT_INDEX=0/1" in out, out.strip()[-300:])

done = run("--module", "super_nuke", "--set", "channels=9000", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("a value past the cap is clamped before the child", "SN_CHANNELS=500" in out, out.strip()[-300:])

print("=== the launcher refuses what it cannot run ===")
done = run("--module", "nonsense", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("an unknown module exits 2", done.returncode == 2, str(done.returncode))
check("the error lists the real keys", "super_nuke" in out, out.strip()[-200:])

done = run("--module", "super_nuke", "--set", "bogus=1", "--dry-run")
check("an unknown field exits 2", done.returncode == 2, str(done.returncode))

done = run("--module", "super_nuke", "--bots", "b9", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("a bot key that is not in the roster exits 2", done.returncode == 2, str(done.returncode))
check("the error names the key", "b9" in out, out.strip()[-200:])

# `--bots b1,b9` used to run b1 and drop b9 without a word, so the run looked
# like the one that was asked for. A key that does not exist is a refusal.
done = run("--module", "super_nuke", "--bots", "b1,b9", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("one bad key in a good list still exits 2", done.returncode == 2, str(done.returncode))
check("the refusal names the key that is missing", "b9" in out, out.strip()[-200:])
check("a refused bot list plans nothing", "would run" not in out, out.strip()[-200:])

# The modules filter GUILD_IDS, so a word there matched no guild and the run
# reported zero with no reason given - a typo that looks like nothing to do.
done = run("--module", "super_nuke", "--guild", "notanid", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("a guild that is not an id exits 2", done.returncode == 2, str(done.returncode))
check("the refusal names the bad scope", "notanid" in out, out.strip()[-200:])
check("a refused scope plans nothing", "would run" not in out, out.strip()[-200:])

done = run("--module", "super_nuke", "--guild", "123,notanid", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("one bad id in a good list is refused", done.returncode == 2, str(done.returncode))
after = out.split("got", 1)[1] if "got" in out else out
check("the refusal names the bad id alone", "notanid" in after and "123" not in after,
      out.strip()[-200:])

done = run("--module", "super_nuke", "--guild", ",,", "--dry-run")
check("a scope with no id in it exits 2", done.returncode == 2, str(done.returncode))

done = run("--module", "super_nuke", "--guild", "123,456", "--dry-run")
out = (done.stdout or "") + (done.stderr or "")
check("two ids are two guilds", "2 guild(s)" in out, out.strip()[-200:])
check("both ids reach the child", "GUILD_IDS=123,456" in out, out.strip()[-200:])

EMPTY = TMP / "empty.json"
EMPTY.write_text(json.dumps({"bots": []}), encoding="utf-8")
done = subprocess.run(
    [sys.executable, "-u", str(ROOT / "tools" / "run_module.py"), "--config", str(EMPTY),
     "--module", "nuke", "--dry-run"],
    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
)
out = (done.stdout or "") + (done.stderr or "")
check("an empty roster exits 2", done.returncode == 2, str(done.returncode))
check("the error says there are no bots", "no bots configured" in out, out.strip()[-200:])

MISSING = TMP / "missing.json"
done = subprocess.run(
    [sys.executable, "-u", str(ROOT / "tools" / "run_module.py"), "--config", str(MISSING),
     "--module", "nuke", "--dry-run"],
    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
)
out = (done.stdout or "") + (done.stderr or "")
check("a missing config exits 2", done.returncode == 2, str(done.returncode))
check("the error names the path", "no config at" in out, out.strip()[-200:])

print("=== the launcher totals what its bots reported ===")
# The panel's headline stat is a fleet number, and per-bot lines only give it
# the busiest bot. The launcher keeps one high-water mark per bot and prints
# the sum in the same shape nuke_fleet uses.
import run_module as L  # noqa: E402

L.STATS.clear()
L.CYCLES.clear()
L.note_counts("b1", "[NUKE] sent 20 messages")
L.note_counts("b1", "[NUKE] media: one file every 2 send(s) - 4 ready")
check("a nuke report is counted", L.STATS.get("b1") == 20, str(L.STATS))
L.note_counts("b1", "[NUKE] sent 4 messages")
check("a later smaller total never wins", L.STATS.get("b1") == 20, str(L.STATS))
L.note_counts("b2", "[OMEGA] flood: {'messages': 512, 'pings': 400, 'files': 4, 'failed': 0}")
check("an omega dict names the bot's total", L.STATS.get("b2") == 512, str(L.STATS))
L.note_counts("b3", "[WEBHOOK] done - 480 webhook messages")
check("a webhook run counts", L.STATS.get("b3") == 480, str(L.STATS))
L.note_counts("b3b", "[WEBHOOK] done \u2014 120 webhook messages")
check("an em-dash webhook report counts too", L.STATS.get("b3b") == 120, str(L.STATS))
L.note_counts("b4", "[SUPER_NUKE] done - 240 pings, 0 failed")
check("a super nuke counts", L.STATS.get("b4") == 240, str(L.STATS))
L.note_counts("b5", "[LOOP] cycle done \u2014 3 channels, 12 messages")
check("a loop cycle counts its messages", L.STATS.get("b5") == 12, str(L.STATS))
L.note_counts("b6", "[NUKE] sent 1,200 messages")
check("commas are stripped", L.STATS.get("b6") == 1200, str(L.STATS))
check("the fleet total is the sum of the bots", sum(L.STATS.values()) == 2584, str(L.STATS))
L.note_counts("b6b", "[DM] done \u2014 120 DMs")
check("a mass DM run counts its DMs", L.STATS.get("b6b") == 120, str(L.STATS))
L.note_counts("b7", "[NUKE] ready as someone - 2 guild(s)")
check("a line with no count adds no bot", "b7" not in L.STATS, str(L.STATS))
# Loop reports per cycle, so its runs only add up if every cycle is kept.
L.note_counts("b8", "[LOOP] cycle done \u2014 3 channels, 12 messages")
L.note_counts("b8", "[LOOP] cycle done \u2014 2 channels, 9 messages")
check("loop cycles add up", L.bot_totals().get("b8") == 21, str(L.bot_totals()))
L.note_counts("b8", "[LOOP] 2 cycle(s) done, stopping")
check("a stop line changes nothing", L.bot_totals().get("b8") == 21, str(L.bot_totals()))
L.STATS.clear()
L.CYCLES.clear()

print("=== a dry run writes nothing ===")
before = sorted(path.name for path in TMP.iterdir())
done = run("--module", "omega", "--set", "oneshot=0", "--dry-run")
after = sorted(path.name for path in TMP.iterdir())
check("the temp dir is unchanged", before == after, f"{before} vs {after}")
check("oneshot=0 is exported as 0", "OMEGA_ONESHOT=0" in (done.stdout or ""), (done.stdout or "").strip()[-200:])

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
