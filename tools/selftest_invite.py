"""tools/invite.py: config shapes, the credential-free dry run, and the report.

    python tools/selftest_invite.py

No network and no tokens. The config directory is a temp dir named in
NUKECORD_CONF, so every path here is the path an installed build takes, not the
checkout's. The failures pinned are the ones that stop a batch before its first
grant: a config that is not a JSON object, a harvest file with one junk row, and
a dry run that demanded an operator token it never used.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import invite as I  # noqa: E402
import paths as P  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' â€” ' + detail if detail else ''}")


TMP = Path(tempfile.mkdtemp(prefix="nukecord-invite-"))

print("=== one config directory, one rule ===")
check("paths.conf_dir() honours NUKECORD_CONF", P.conf_dir() == Path(
    os.environ.get("NUKECORD_CONF") or P.ROOT / "NukeBotConfig"), str(P.conf_dir()))
check("invite.CONF comes from paths", I.CONF.resolve() == P.conf_dir().resolve(),
      f"invite {I.CONF} paths {P.conf_dir()}")

# The rule was copied into a dozen tools and one of them always lagged. A tool
# that hard-codes the checkout's directory reports an empty fleet in an install
# whose config lives in APPDATA, so this scans for the old spelling.
hard = []
for path in sorted((ROOT / "tools").glob("*.py")):
    if path.name == "paths.py" or "selftest" in path.name or path.name.endswith("_selftest.py"):
        continue
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if 'ROOT / "NukeBotConfig"' in line:
            hard.append(f"{path.name}:{number}")
check("no shipped tool hard-codes ROOT/NukeBotConfig", not hard, ", ".join(hard))

# The other spelling of the same mistake: a tool that guesses
# %APPDATA%\Nukecord\config.json instead of asking paths.conf_dir(). It reads an
# empty fleet from a checkout and misses NUKECORD_CONF in a packaged install.
hard_home = []
for path in sorted((ROOT / "tools").glob("*.py")):
    if path.name == "paths.py" or "selftest" in path.name or path.name.endswith("_selftest.py"):
        continue
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if '"AppData" / "Roaming" / "Nukecord"' in line or 'environ["APPDATA"]' in line:
            hard_home.append(f"{path.name}:{number}")
check("no shipped tool guesses the AppData config path", not hard_home, ", ".join(hard_home))

converted = [name for name in ("live_range.py", "strip_admin.py", "unban.py",
                               "small_omega_config.py")
             if "conf_dir" in (ROOT / "tools" / name).read_text(encoding="utf-8")]
check("the harnesses share the one config rule", len(converted) == 4,
      "missing: " + ", ".join(n for n in ("live_range.py", "strip_admin.py", "unban.py",
                                         "small_omega_config.py") if n not in converted))


def run(args, env_over=None, expect=0):
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUKECORD_")}
    env.pop("CONFIG_PATH", None)
    env.update(env_over or {}, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "invite.py"), *args],
        cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=120,
    )
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def conf_with(payload) -> Path:
    """A fresh config directory holding exactly this config.json."""
    home = Path(tempfile.mkdtemp(prefix="nukecord-invite-cfg-", dir=str(TMP)))
    target = home / "config.json"
    if isinstance(payload, str):
        target.write_text(payload, encoding="utf-8")
    else:
        target.write_text(json.dumps(payload), encoding="utf-8")
    return home


print("=== a config that is not an object is refused by name ===")
cases = [
    ("a missing file", None, "missing"),
    ("a truncated file", '{"bots": [', "not valid JSON"),
    ("an array", '[]', "must be a JSON object"),
    ("a bare string", '"hello"', "must be a JSON object"),
    ("a null", 'null', "must be a JSON object"),
]
for label, payload, needle in cases:
    home = Path(tempfile.mkdtemp(prefix="nukecord-invite-bad-", dir=str(TMP)))
    if payload is not None:
        (home / "config.json").write_text(payload, encoding="utf-8")
    code, out = run(["--dry-run"], {"NUKECORD_CONF": str(home)})
    check(f"{label} refuses and says {needle!r}", code != 0 and needle in out,
          f"exit {code}: {out.strip().splitlines()[-1] if out.strip() else ''}"[:110])

home = conf_with('\ufeff{"bots": []}')
code, out = run(["--dry-run"], {"NUKECORD_CONF": str(home)})
check("a BOM is not a reason to refuse", "no bots configured" in out, out.strip()[-90:])

print("=== rows that are not what the schema promised are skipped, not fatal ===")
cfg = {
    "bots": [
        "not-a-row",
        {"name": "b1", "token": "  tok1  ", "application_id": 111},
        {"token": "tok2"},
        {"name": "b3", "token": ""},
        None,
        {"name": ["b4"], "token": 555, "bot_id": "stale"},
    ]
}
rows = I.fleet(cfg)
check("three usable bots out of six rows", len(rows) == 3, str([r["name"] for r in rows]))
check("token is stripped text", rows[0]["token"] == "tok1", repr(rows[0]["token"]))
check("a numeric application_id becomes text", rows[0]["app_id"] == "111", repr(rows[0]["app_id"]))
check("a missing name becomes bot<index>", rows[1]["name"] == "bot2", repr(rows[1]["name"]))
check("application_id is what the grant uses", rows[1]["app_id"] is None, repr(rows[1]["app_id"]))
check("an app id that is only a bot_id is still a grant", rows[2]["app_id"] == "stale",
      repr(rows[2]["app_id"]))
check("a list name is text, not an exception", rows[2]["name"] == "['b4']", repr(rows[2]["name"]))
check("fleet({}) is empty, not a KeyError", I.fleet({}) == [])
check("fleet on a non-dict bots value is empty", I.fleet({"bots": {"a": 1}}) == [])

print("=== the operator token: harvest first, config second ===")
home = conf_with({"bots": [], "operator_token": "  from-config  "})
os.environ["NUKECORD_CONF"] = str(home)
I.CONF = Path(home)
check("config.operator_token is used when harvest is absent",
      I.load_operator({"operator_token": "  from-config  "}) == "from-config")

(home / "harvest.json").write_text(json.dumps({"valid": [
    {"token": "", "validation": {"bot": False}},
    "junk",
    {"token": "bot-entry", "validation": {"bot": True}},
    {"token": 42, "validation": {"bot": False}},
]}), encoding="utf-8")
check("a bot row in harvest is not an operator", I.load_operator({}) == "42")

(home / "harvest.json").write_text("{not json", encoding="utf-8")
check("a broken harvest file falls through to config",
      I.load_operator({"operator_token": "cfg"}) == "cfg")

(home / "harvest.json").write_text('{"valid": {"a": 1}}', encoding="utf-8")
try:
    I.load_operator({})
    ok, detail = False, "no SystemExit"
except SystemExit as exc:
    ok, detail = "no operator" in str(exc), str(exc)
check("no operator anywhere is one sentence", ok, detail)

print("=== the dry run needs no credentials ===")
home = Path(tempfile.mkdtemp(prefix="nukecord-invite-dry-", dir=str(TMP)))
(home / "config.json").write_text(json.dumps({"bots": [
    {"name": "b1", "token": "tok1", "application_id": "111"},
    {"name": "b2", "token": "tok2", "application_id": "222"},
]}), encoding="utf-8")
code, out = run(["--dry-run", "--guild", "123456789012345678"], {"NUKECORD_CONF": str(home)})
check("dry run exits 0 with no operator token", code == 0, f"exit {code}")
check("dry run says the operator is unused", "not used (dry run)" in out, out.strip()[:100])
check("dry run prints both grants", "would grant b1" in out and "would grant b2" in out,
      out.strip()[-120:])
check("dry run touches no network", "authenticated as" not in out, "")
code, out = run(["--dry-run", "--guild", "sandbox"], {"NUKECORD_CONF": str(home)})
check("a guild name is left unresolved and said so", code == 0 and "resolved at run time" in out,
      f"exit {code}: {out.strip()[-100:]}")

code, out = run(["--dry-run", "--bot", "B2", "--guild", "123456789012345678"],
                {"NUKECORD_CONF": str(home)})
check("--bot matches without case", "would grant b2" in out and "would grant b1" not in out,
      out.strip()[-120:])
code, out = run(["--dry-run", "--bot", "nope", "--guild", "123456789012345678"],
                {"NUKECORD_CONF": str(home)})
check("an unknown bot name is refused by name", code != 0 and "no bot named" in out,
      f"exit {code}: {out.strip()[-90:]}")

print("=== the sandbox lock answers only when --guild is absent ===")
lock_home = Path(tempfile.mkdtemp(prefix="nukecord-invite-lock-", dir=str(TMP)))
(lock_home / "config.json").write_text(json.dumps({"bots": [
    {"name": "b1", "token": "tok1", "application_id": "111"}]}), encoding="utf-8")
code, out = run(["--dry-run"], {"NUKECORD_CONF": str(lock_home)})
check("no lock and no --guild says pass --guild", code != 0 and "pass --guild" in out,
      f"exit {code}: {out.strip()[-90:]}")
(lock_home / "sandbox_lock.json").write_text(json.dumps({"guild_id": 1576774477264457858}),
                                             encoding="utf-8")
code, out = run(["--dry-run"], {"NUKECORD_CONF": str(lock_home)})
check("a numeric guild_id in the lock still resolves",
      code == 0 and "1576774477264457858" in out, f"exit {code}: {out.strip()[-110:]}")
(lock_home / "sandbox_lock.json").write_text("{oops", encoding="utf-8")
code, out = run(["--dry-run"], {"NUKECORD_CONF": str(lock_home)})
check("a broken lock is a sentence, not a traceback",
      code != 0 and "pass --guild" in out and "Traceback" not in out,
      f"exit {code}: {out.strip()[-90:]}")

print("=== one row that is not an object cannot walk the confirm pass ===")
import asyncio  # noqa: E402


class FakeClient:
    def __init__(self, guilds):
        self._guilds = guilds

    async def guilds(self):
        return self._guilds


rows = asyncio.run(I.confirm(FakeClient([None, "junk", {"id": 123}]),
                             "123", [{"name": "b1", "app_id": None}]))
check("a guild list with junk rows answers False, not AttributeError",
      rows == {"b1": False}, str(rows))

print()
if fails:
    print(f"{fails} failure(s)")
else:
    print("failures: 0")
sys.exit(1 if fails else 0)
