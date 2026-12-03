"""Offline check for the panel prune: no server, no network, no token use."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web" / "server"))
sys.path.insert(0, str(ROOT / "tools"))

import app  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


roster = [{"key": "b1"}, {"key": "b2"}, {"key": "b3"}, {"key": "b4"}]

print("=== stale keys dropped ===")
panel = {"selected": ["b1", "b2", "b3", "b4", "b5"], "account": "vuumm"}
out = app._live_panel(panel, roster)
check("b5 removed", out["selected"] == ["b1", "b2", "b3", "b4"], str(out["selected"]))
check("other keys untouched", out["account"] == "vuumm")

print("=== order preserved, non-strings coerced ===")
out = app._live_panel({"selected": ["b2", "b9", "b1"]}, roster)
check("kept in order", out["selected"] == ["b2", "b1"], str(out["selected"]))
out = app._live_panel({"selected": [None, "b1", 5]}, roster)
check("junk dropped, b1 kept", out["selected"] == ["b1"], str(out["selected"]))

print("=== empty roster leaves the selection alone ===")
panel = {"selected": ["b1", "b5"]}
out = app._live_panel(panel, [])
check("nothing pruned when the config is unreadable", out["selected"] == ["b1", "b5"], str(out["selected"]))

print("=== missing selected key is tolerated ===")
out = app._live_panel({}, roster)
check("defaults to empty", out["selected"] == [], str(out["selected"]))

print("=== build_spec still filters selection through the roster ===")
app.STATE["data"] = {}
spec = app.build_spec("nuke the fleet")
check("spec bots are real keys", all(b in {"b1", "b2", "b3", "b4"} for b in spec["bots"]), str(spec["bots"]))
check("spec bot count matches", spec["bot_count"] == len(spec["bots"]), f"{spec['bot_count']} vs {len(spec['bots'])}")

print("=== a BOM in config.json does not read as an empty fleet ===")
import json as _json  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

payload = {
    "panel": {"selected": ["b1", "b9"], "account": "x"},
    "bots": [{"token": "tok", "name": "one"}],
}
with tempfile.TemporaryDirectory() as tmp:
    for label, encoding in (("bom", "utf-8-sig"), ("no bom", "utf-8")):
        target = _Path(tmp) / f"{label.replace(' ', '-')}.json"
        target.write_text(_json.dumps(payload), encoding=encoding)
        cfg = app.deploy.read_config(target)
        check(f"{label}: config parses", len(cfg.get("bots") or []) == 1, str(cfg)[:60])
        panel = app.deploy.read_panel(target)
        check(f"{label}: panel survives", panel.get("selected") == ["b1", "b9"], str(panel.get("selected")))

print("=== the panel tells the truth about what it is showing ===")
UI = (ROOT / "web" / "ui" / "app.js").read_text(encoding="utf-8")
# The stream carries what happens next. The Log view used to paint nothing until
# the next event, because nothing ever read the ring the server already had.
check("the log view backfills from /api/log", 'api("/api/log")' in UI, "no /api/log call")
check("the backfill runs on first look", 'view === "log" && !S.log.length' in UI, "no show() hook")
# 0 rps is a reading — a collapsed governor — not a missing value.
check("rps 0 is not painted as 48", "m.rps || 48" not in UI, "falsy fallback is back")
check("rps keeps a numeric guard", "Number(m.rps)" in UI, "no numeric guard")
# The retry field is repainted every second from server state. It must not be
# rewritten while the operator's edit is still unsubmitted — the click that
# followed sent the restored value, and an empty field read as the old budget.
check("an edited retry field is not repainted", "!supDirty.retries" in UI, "no dirty guard")
check("editing the field marks it dirty", 'supDirty.retries = true' in UI, "no input listener")
check("the submitted value clears the dirty mark", "supDirty.retries = false" in UI, "never clears")
# Number("   ") is 0: a whitespace-only field used to set the budget to zero.
check("a whitespace-only retry field is refused", "raw.trim()" in UI, 'raw === "" is back')

print("=== every palette row says what it does ===")
# The command box paints one row per entry with a description column. A row with
# no description is a dead-looking control: the operator cannot tell Enter from
# a rough spec, so the table has to be complete before it can be searched.
commands = UI.split("const COMMANDS = {", 1)[1].split("\n};", 1)[0]
rows = re.findall(r'^\s{2}"?([a-z][a-z ]*)"?:\s*\{\s*desc:\s*"([^"]*)"', commands, re.M)
check("the command table was found", len(rows) >= 15, str(len(rows)))
blank = [name for name, desc in rows if not desc.strip()]
check("no command row paints a blank description", not blank, ", ".join(blank))
check("a fallback exists for a missing summary", "NO_SUMMARY" in UI, "no fallback in paletteEntries")

import modules as catalogue  # noqa: E402

summaries = [(m["key"], str(m.get("summary") or "").strip()) for m in catalogue.public()]
check("every module has a summary", all(text for _key, text in summaries),
      ", ".join(key for key, text in summaries if not text))

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
