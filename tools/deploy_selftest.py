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


async def _async_value(value):
    """Stub transport: one answer, no socket."""
    return value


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

        # A type in the wrong place is a hand-edit, not a reason to lose the
        # whole deploy view. Each of these raised AttributeError before: `.strip()`
        # on a number, `.get()` on a string panel block.
        for name, junk in [
            ("operator_token", {"operator_token": 12345}),
            ("panel", {"panel": "fast"}),
            ("panel token", {"panel": {"tokens": [{"token": 99}]}}),
            ("panel name", {"panel": {"tokens": [{"token": "t", "name": ["x"]}]}}),
        ]:
            try:
                got = deploy.operator_tokens(junk)
                ok = isinstance(got, list) and all(isinstance(o["token"], str) for o in got)
            except Exception as exc:  # noqa: BLE001
                ok, got = False, f"{type(exc).__name__}: {exc}"
            check(f"a wrong-type {name} does not raise", ok, str(got)[:60])

        for name, me, want in [("global_name", {"global_name": 5}, "5"),
                                ("username", {"username": ["a"]}, "account")]:
            try:
                got = deploy.readable_name(me)
                ok = isinstance(got, str) and got == want
            except Exception as exc:  # noqa: BLE001
                ok, got = False, f"{type(exc).__name__}: {exc}"
            check(f"readable_name survives a {name} of the wrong type", ok, str(got)[:40])

    print("\n[probe errors read like sentences]")
    # Pasting a token is the first thing a buyer does. A 401 used to read
    # "RestError: GET /users/@me -> 401: {'message': '401: Unauthorized', ...}".
    class _Err(Exception):
        def __init__(self, status):
            self.status = status
            super().__init__(f"GET /users/@me -> {status}")

    for status, want in [(401, "rejected that token"), (403, "refused that account"),
                         (429, "rate limiting"), (500, "answered 500")]:
        line = deploy.explain_error(_Err(status))
        check(f"a {status} reads like a sentence", want in line, line)
        check(f"a {status} names no exception class", "Error:" not in line, line)
    check("a timeout reads like a sentence",
          "did not answer" in deploy.explain_error(TimeoutError()), deploy.explain_error(TimeoutError()))
    check("a connector error mentions the connection",
          "could not reach Discord" in deploy.explain_error(RuntimeError("Connector closed")), "")
    check("a junk status does not raise",
          isinstance(deploy.explain_error(_Err(object())), str), "")
    check("an unknown error keeps its text",
          "socket gone" in deploy.explain_error(RuntimeError("socket gone")), "")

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

    print("\n[guild list pagination]")
    # /users/@me/guilds hands back at most 200 rows and takes `after` for the
    # next page. A single-page read is how the panel told an operator that a
    # bot was missing from a guild it was standing in: the row was on page two.
    import rest as _rest
    import invite as _invite

    class _PagedClient:
        """A Client whose transport is a list of pages and a request log."""

        def __init__(self, pages: list, ignore_after: bool = False) -> None:
            self.pages = pages
            self.ignore_after = ignore_after
            self.calls: list[dict] = []

        async def try_request(self, method: str, route: str, **kw):
            params = dict(kw.get("params") or {})
            self.calls.append(params)
            index = 0 if self.ignore_after else min(len(self.calls) - 1, len(self.pages) - 1)
            return self.pages[index] if self.pages else None

    def page(start: int, count: int) -> list[dict]:
        return [{"id": str(start + i), "name": f"g{start + i}"} for i in range(count)]

    client = _PagedClient([page(1, 200), page(201, 200), page(401, 5)])
    rows = asyncio.run(_rest.Client.guilds(client))
    check("three pages are all read", len(rows) == 405, str(len(rows)))
    check("the cursor is the last id of each page",
          [c.get("after") for c in client.calls] == [None, "200", "400"],
          str([c.get("after") for c in client.calls]))
    check("no guild is counted twice", len({r["id"] for r in rows}) == len(rows))

    # A bot token's route ignores `after`; the same page arriving twice must
    # stop the loop instead of filling the list with duplicates.
    stubborn = _PagedClient([page(1, 200)], ignore_after=True)
    rows = asyncio.run(_rest.Client.guilds(stubborn))
    check("a server that ignores after cannot loop", len(rows) == 200, str(len(rows)))
    check("it is asked twice, no more", len(stubborn.calls) == 2, str(len(stubborn.calls)))

    for payload in (None, True, {"message": "nope"}):
        # 403/404 come back as None and a bodiless success as True; neither is
        # an empty account, and neither may raise out of a snapshot.
        bare = _PagedClient([])
        bare.try_request = lambda *a, _p=payload, **k: _async_value(_p)
        check(f"a non-list payload reads as no guilds ({payload!r})",
              asyncio.run(_rest.Client.guilds(bare)) == [])

    print("\n[fleet and operator reads survive a hand-edited file]")
    app_id = "907000000000000001"
    bots = _invite.fleet({"bots": [
        "not a dict",
        {"name": "old config", "token": "t-old", "bot_id": app_id},
        {"name": "new config", "token": "t-new", "application_id": app_id},
        {"name": "empty", "token": ""},
    ]})
    check("a non-dict bot row is skipped", len(bots) == 2, str(bots))
    check("bot_id stands in for a missing application_id", bots[0]["app_id"] == app_id, str(bots[0]))
    check("application_id still wins", bots[1]["app_id"] == app_id, str(bots[1]))

    saved_conf = _invite.CONF
    harvest_dir = Path(tempfile.mkdtemp(prefix="nuke-harvest-"))
    try:
        _invite.CONF = harvest_dir
        (harvest_dir / "harvest.json").write_text("{not json", encoding="utf-8")
        check("a broken harvest file falls back to the config token",
              _invite.load_operator({"operator_token": "from-config"}) == "from-config")
        (harvest_dir / "harvest.json").write_text(json.dumps(
            {"valid": ["junk", {"validation": {"bot": True}, "token": "bot-token"},
                       {"validation": {"bot": False}, "token": "user-token"}]}),
            encoding="utf-8")
        check("a bot entry is not an operator",
              _invite.load_operator({}) == "user-token")
    finally:
        _invite.CONF = saved_conf

    print("\n[confirm reads the whole list]")
    target = "1576774477264457858"

    class _Operator:
        def __init__(self, shown: list[dict]) -> None:
            self.shown = shown

        async def guilds(self):
            return self.shown

    class _BotClient:
        def __init__(self, *a, **kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def identify(self):
            return {"_is_bot": True}

        async def guilds(self):
            return [{"id": target}]

    saved_client = _invite.Client
    _invite.Client = _BotClient
    try:
        one = [{"name": "b1", "token": "t1", "app_id": app_id}]
        late = _Operator([{"id": "1"}, {"id": target}])
        check("a guild on page two still confirms",
              asyncio.run(_invite.confirm(late, target, one)) == {"b1": True})
        check("an operator without the guild confirms nothing",
              asyncio.run(_invite.confirm(_Operator([{"id": "1"}]), target, one)) == {"b1": False})
        check("a row with no id does not raise",
              asyncio.run(_invite.confirm(_Operator([{"name": "no id"}]), target, one)) == {"b1": False})
    finally:
        _invite.Client = saved_client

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
    check("the port match survives a split chunk", "tail = (tail + text)" in main_js,
          "stdout is matched per chunk")
    check("an external link must be http(s)", 'if (/^https?:\\/\\//i.test(url)) shell.openExternal(url);'
          in main_js, "openExternal is called with any string")
    check("the window cannot navigate away from the engine",
          'on("will-navigate"' in main_js, "no will-navigate guard")
    app_js = (ROOT / "web" / "ui" / "app.js").read_text(encoding="utf-8")
    # A server the sweep never reached is not a failure, in the summary line or
    # in the toast colour: both read `!row.ok` and both had to learn about
    # `unread`.
    check("an unread server does not turn the sweep toast red",
          "!row.ok && !row.unread" in app_js, "the toast counts unread rows as failures")
    release_ps1 = (ROOT / "tools" / "release.ps1").read_text(encoding="utf-8")
    # The release workflow and the suites workflow are independent jobs, so a
    # red suite used to ship. The gate is what stops that.
    check("publishing refuses a red CI run",
          'if ($run.conclusion -ne "success")' in release_ps1,
          "release.ps1 publishes whatever CI said")
    check("the CI gate names the run it refused", "$($run.html_url)" in release_ps1,
          "a refusal with no URL is not actionable")
    check("a gate that cannot read runs still releases",
          "releasing without a verdict" in release_ps1, "the gate can block on its own plumbing")
    check("the gate can be skipped on purpose", "[switch] $SkipCI" in release_ps1, "")
    check("the gate can be proven without a release", "[switch] $CIGateOnly" in release_ps1, "")

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("failed: " + ", ".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
