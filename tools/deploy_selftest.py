"""
deploy_selftest.py — assertions over the panel backend. No window involved.

Covers the things a screenshot cannot: panel persistence round-trips, the
token inventory merge, the pasted-token probe, the missing-bot maths, and the
argv the Nuke button hands to the fleet runner.

    python tools/deploy_selftest.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Discord's own strings are not all cp1252-encodable; echoing them to a console
# that inherited that code page raises mid-print and fails an otherwise green run.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / "tools"))

import deploy  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        PASS.append(name)
        print(f"  ok   {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL {name}  {detail}")


def make_fixture(tmp: Path) -> Path:
    """A config the suite owns, so the assertions do not depend on this machine.

    The suite used to read the operator's live config. That works on the machine
    it was written on and fails everywhere else: a clean checkout has no
    NukeBotConfig at all, so the roster came back empty and the missing-bot
    maths raised KeyError on a key it assumed existed. Build the fleet here
    instead - four tokens with distinct app ids, one panel token, no network.
    """
    path = tmp / "config.json"
    path.write_text(json.dumps({
        "token": "operator-token-fixture",
        "bots": [
            {
                "name": f"fixture bot {i}",
                "token": f"bot-token-fixture-{i}",
                "application_id": str(100000000000000000 + i),
                "valid": True,
                "key": f"b{i}",
            }
            for i in range(1, 5)
        ],
        "panel": {"account": "fixture", "tokens": [{"token": "panel-token-fixture", "name": "pasted"}]},
    }, indent=2), encoding="utf-8")
    return path


def main() -> int:
    # Keep this name distinct from the `tmp` used further down for panel
    # persistence: rebinding the only reference to a TemporaryDirectory makes
    # CPython finalize it, which deletes the fixture before the nuke_fleet
    # subprocess can read it. That failure looks like "no bots configured".
    fixture_dir = tempfile.TemporaryDirectory()
    fixture = make_fixture(Path(fixture_dir.name))
    os.environ["CONFIG_PATH"] = str(fixture)
    deploy.CONFIG_PATH = fixture
    deploy.HARVEST_PATH = Path(fixture_dir.name) / "harvest.json"

    cfg = deploy.read_config()
    print(f"config : {deploy.CONFIG_PATH}")
    print(f"bots   : {len(cfg.get('bots') or [])}")

    print("\n[inventory]")
    roster = deploy.bot_roster(cfg)
    check("roster non-empty", bool(roster), str(len(roster)))
    check("roster keys sequenced", [b["key"] for b in roster] == [f"b{i}" for i in range(1, len(roster) + 1)])
    check("every roster entry has an app id", all(b["app_id"] for b in roster),
          str([b["name"] for b in roster if not b["app_id"]]))
    operators = deploy.operator_tokens(cfg)
    check("operator inventory non-empty", bool(operators))
    check("operator inventory is not bots",
          all(o["source"] != "bots" for o in operators))

    print("\n[panel persistence]")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps({"token": "keep-me", "bots": [], "panel": {"selected": ["b1"]}}), encoding="utf-8")
        panel = deploy.read_panel(path)
        check("defaults filled", set(deploy.PANEL_DEFAULTS) <= set(panel), str(panel))
        panel["last_guild"] = "42"
        panel["dry_run"] = True
        check("write_panel ok", deploy.write_panel(panel, path))
        again = json.loads(path.read_text(encoding="utf-8"))
        check("unrelated key survives", again.get("token") == "keep-me")
        check("round trip", deploy.read_panel(path)["last_guild"] == "42")
        check("bool round trip", deploy.read_panel(path)["dry_run"] is True)
        # The autopilot switch is panel state like any other: armed has to come
        # back armed, or the operator's brake/loop choice is lost on reload.
        panel["auto"] = True
        deploy.write_panel(panel, path)
        check("auto round trip", deploy.read_panel(path)["auto"] is True)
        check("write_panel leaves no temp file", not (Path(tmp) / "config.json.tmp").exists())
        # A panel token must show up in the inventory and survive a re-read.
        again["panel"]["tokens"] = [{"token": "panel-token-xyz", "name": "pasted"}]
        path.write_text(json.dumps(again), encoding="utf-8")
        tokens = [o["token"] for o in deploy.operator_tokens(json.loads(path.read_text(encoding="utf-8")))]
        check("panel token joins the inventory", "panel-token-xyz" in tokens)

        # A config whose JSON is a list parses cleanly and then breaks at the
        # first .get() — read_panel, write_panel and every route go through
        # read_config, so the shape is repaired there, not in each caller.
        path.write_text("[1, 2, 3]", encoding="utf-8")
        check("a list-shaped config reads as empty", deploy.read_config(path) == {},
              str(deploy.read_config(path)))
        check("read_panel survives a list-shaped config",
              set(deploy.PANEL_DEFAULTS) <= set(deploy.read_panel(path)))
        check("write_panel survives a list-shaped config",
              deploy.write_panel({"last_guild": "7"}, path) is True
              and deploy.read_panel(path)["last_guild"] == "7")
        path.write_text('"a string"', encoding="utf-8")
        check("a string-shaped config reads as empty", deploy.read_config(path) == {})

    print("\n[missing-bot maths]")
    guild = "1574582874718609468"
    state = {b["key"]: {"ok": True, "guild_ids": {guild}} for b in roster}
    check("no missing when all in", deploy.missing_bots(roster, state, guild, [b["key"] for b in roster]) == [])
    state["b2"]["guild_ids"] = set()
    missing = deploy.missing_bots(roster, state, guild, [b["key"] for b in roster])
    check("one missing detected", [m["key"] for m in missing] == ["b2"], str([m["key"] for m in missing]))
    check("unticked ignored", deploy.missing_bots(roster, state, guild, ["b1"]) == [])
    state["b3"]["ok"] = False
    check("dead token skipped", [m["key"] for m in deploy.missing_bots(roster, state, guild, ["b2", "b3"])] == ["b2"])
    check("present count", deploy.present_count(roster, state, guild) == len(roster) - 2,
          str(deploy.present_count(roster, state, guild)))

    print("\n[bounded probe]")
    # A token that never answers must cost the operator a row with an error, not
    # a panel that never opens. _snapshot_now is the network half, so stubbing it
    # is enough to prove the deadline without a socket.
    import time as _time

    async def _never(_token: str, _label: str, _counts: bool) -> dict:
        await asyncio.sleep(3600)
        return {}

    async def _boom(_token: str, _label: str, _counts: bool) -> dict:
        raise RuntimeError("socket gone")

    saved_now, saved_seconds = deploy._snapshot_now, deploy.PROBE_SECONDS
    try:
        deploy._snapshot_now = _never
        deploy.PROBE_SECONDS = 0.05
        started = _time.perf_counter()
        record = asyncio.run(deploy.probe_account("stalled-token"))
        took = _time.perf_counter() - started
        check("a stalled probe returns", took < 5, f"{took:.1f}s")
        check("a stalled probe is not ok", record.get("ok") is False, str(record))
        check("a stalled probe names the wait", "no answer in" in record.get("error", ""),
              str(record.get("error")))
        check("a stalled probe still carries the shape",
              record.get("me") == {} and record.get("guilds") == [], str(record))

        deploy._snapshot_now = _boom
        record = asyncio.run(deploy.probe_account("broken-token"))
        check("a raising probe is a row, not a crash", record.get("ok") is False, str(record))
        check("a raising probe keeps the message", "socket gone" in record.get("error", ""),
              str(record.get("error")))
    finally:
        deploy._snapshot_now = saved_now
        deploy.PROBE_SECONDS = saved_seconds

    print("\n[live probe of the operator token]")
    # This is the one part of the suite that talks to Discord, so it only runs
    # when somebody asks for it. CI has no token and should not need one: every
    # other assertion here is offline, and a live probe that silently skipped
    # would be a green line covering nothing.
    if os.environ.get("NUKECORD_LIVE") == "1":
        operator = operators[0]["token"]
        record = asyncio.run(deploy.probe_account(operator))
        check("probe ok", bool(record.get("ok")), record.get("error", ""))
        check("probe has an id", bool((record.get("me") or {}).get("id")), str(record.get("me")))
        check("probe resolved a name", bool(record.get("label")), str(record.get("label")))
        check("probe cached an avatar", bool(deploy.avatar_file(record.get("me") or {}).is_file()))
        check("probe filtered to manageable",
              len(record.get("manageable") or []) <= len(record.get("guilds") or []))
        for item in (record.get("manageable") or [])[:4]:
            print(f"    {item.get('name'):<30} members={item.get('approximate_member_count')}")
    else:
        print("  --   skipped (set NUKECORD_LIVE=1 with a real token to probe)")

    print("\n[nuke argv]")
    script = ROOT / "tools" / "nuke_fleet.py"
    result = subprocess.run(
        [sys.executable, "-u", str(script), "--dry-run", "--config", str(fixture), "--bots", "b1,b2"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT,
    )
    check("nuke_fleet dry run exits 0", result.returncode == 0, result.stderr[-200:])
    check("nuke_fleet lists two bots", result.stdout.count("b1") >= 1 and "b2" in result.stdout)
    print("    " + "\n    ".join(result.stdout.strip().splitlines()[:5]))

    print("\n[packaging]")
    pkg = json.loads((ROOT / "web" / "electron" / "package.json").read_text(encoding="utf-8"))
    resources = [row for row in pkg.get("build", {}).get("extraResources", [])
                 if isinstance(row, dict)]
    tos = {row.get("to") for row in resources}
    check("the package ships the engine", "functions" in tos, str(sorted(tos)))
    check("the package ships the panel", "ui" in tos)
    check("the package ships a media seed", "seed/media" in tos, str(sorted(tos)))
    main_js = (ROOT / "web" / "electron" / "main.js").read_text(encoding="utf-8")
    check("the shell seeds media into the app home", "seed\", \"media\"" in main_js
          or 'seed", "media"' in main_js, "no seed/media copy in main.js")
    check("the shell never overwrites a media file", "!fs.existsSync(to)" in main_js)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("failed: " + ", ".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
