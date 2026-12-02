"""tools/fleet.py: token discovery, the sandbox lock, and per-token metrics.

    python tools/selftest_fleet.py

No network and no tokens: `discover()` is pointed at a temp directory and the
drain loop runs against a fake client, so every decision here is exercised
directly. The failures pinned here are the ones a buyer meets first — a
hand-edited config, and two bots that happen to share a display name.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import fleet as F  # noqa: E402
from rest import RestError  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


TMP = Path(tempfile.mkdtemp(prefix="nukecord-fleet-"))


def write(name: str, payload) -> None:
    target = TMP / name
    if isinstance(payload, str):
        target.write_text(payload, encoding="utf-8")
    else:
        target.write_text(json.dumps(payload), encoding="utf-8")


print("=== a hand-edited value becomes a string, not an exception ===")
for value, want in [(None, ""), (5, "5"), ("  tok  ", "tok"), (["a"], "['a']"),
                    ({"a": 1}, "{'a': 1}"), (0, "0")]:
    try:
        got = F._text(value)
        ok = got == want
    except Exception as exc:  # noqa: BLE001
        ok, got = False, f"{type(exc).__name__}: {exc}"
    check(f"_text({value!r}) is a string", ok, str(got)[:60])

print("=== a file that is not a JSON object is {} ===")
check("a missing file is {}", F._object(TMP / "nope.json") == {}, "")
write("junk.json", "{ this is not json")
check("junk JSON is {}", F._object(TMP / "junk.json") == {}, "")
write("list.json", [1, 2])
check("a JSON array is {}", F._object(TMP / "list.json") == {}, "")
write("ok.json", {"token": "t"})
check("an object is itself", F._object(TMP / "ok.json") == {"token": "t"}, "")
# An editor that writes a BOM must not read as an empty fleet.
(TMP / "bom.json").write_text("\ufeff{\"token\": \"t\"}", encoding="utf-8")
check("a BOM does not hide the file", F._object(TMP / "bom.json") == {"token": "t"}, "")

check("_dicts skips what is not a row", F._dicts([{"a": 1}, "x", 3, [], {"b": 2}]) == [{"a": 1}, {"b": 2}], "")
check("_dicts on a non-list is empty", F._dicts(None) == [] and F._dicts({"a": 1}) == [], "")

print("=== discover: every shape the files can arrive in ===")
F.CONF = TMP
write("config.json", {"token": "root-token", "bots": [
    {"name": "one", "token": "tok-one"},
    {"name": "two", "token": 22222},
    {"token": "tok-one"},
    "not a bot",
]})
write("harvest.json", {"valid": [
    {"token": "harv-ok", "validation": {"username": "harvested"}},
    {"token": "harv-meta", "validation": "not an object"},
    {"token": ""},
]})
found = F.discover()
by_token = {ref.token: ref for ref in found}
check("the root token is found", by_token.get("root-token") is not None, str(sorted(by_token)))
check("a numeric token becomes text", by_token.get("22222") is not None, str(sorted(by_token)))
check("the same token is listed once", len([r for r in found if r.token == "tok-one"]) == 1,
      str([r.token for r in found]))
check("a non-object bot row is skipped", "not a bot" not in by_token, str(sorted(by_token)))
check("a harvest username is used", by_token["harv-ok"].name == "harvested", by_token["harv-ok"].name)
check("junk harvest metadata still names the row",
      by_token["harv-meta"].name == "harvest1", by_token["harv-meta"].name)
check("an empty token is not a token", "" not in by_token, str(sorted(by_token)))
check("every source is named", {r.source for r in found} == {"config.token", "config.bots", "harvest"},
      str(sorted({r.source for r in found})))

write("config.json", "{ broken")
write("harvest.json", json.dumps({"valid": "not a list"}))
check("a broken config is an empty fleet, not a traceback", F.discover() == [], str(F.discover()))
(TMP / "config.json").unlink()
check("a missing config is an empty fleet", F.discover() == [], "")

print("=== the sandbox lock is only needed when --guild is absent ===")
(TMP / "sandbox_lock.json").unlink(missing_ok=True)
check("no lock file is no guild", F.sandbox_guild() == "", "")
write("sandbox_lock.json", "{ not json")
check("a broken lock is no guild", F.sandbox_guild() == "", "")
write("sandbox_lock.json", {"guild_id": 123})
check("a numeric guild id becomes text", F.sandbox_guild() == "123", F.sandbox_guild())
write("sandbox_lock.json", {"guild_id": " 42 "})
check("a padded guild id is stripped", F.sandbox_guild() == "42", F.sandbox_guild())


class FakeStats:
    def __init__(self, requests=0, ratelimited=0):
        self.requests = requests
        self.ratelimited = ratelimited


class FakeClient:
    def __init__(self, requests=0, ratelimited=0):
        self.stats = FakeStats(requests, ratelimited)


async def ok_worker(client, item):
    return None


async def bad_worker(client, item):
    raise RestError(500, {"message": "boom"}, "POST", "/x")


print("=== two bots with one display name are two rows ===")
refs = [
    F.TokenRef(token="t1", name="same", source="config.bots", client=FakeClient(10, 1)),
    F.TokenRef(token="t2", name="same", source="config.bots", client=FakeClient(20, 2)),
]
out = asyncio.run(F.run_fleet(refs, [1, 2, 3], ok_worker, rps=8, concurrency=2))
rows = out["per_token"]
check("the run counts every item", out["done"] == 3 and out["failed"] == 0, str(out))
check("the run has one row per token", len(rows) == 2, str(rows))
check("the first row keeps its own client stats", rows["same"]["requests"] == 10, str(rows))
check("the second row is labelled apart", "same #2" in rows, str(rows))
check("the second row keeps its own client stats", rows.get("same #2", {}).get("requests") == 20, str(rows))
check("a rate is reported per row", rows["same"]["rps"] >= 0, str(rows))

out = asyncio.run(F.run_fleet(refs, [1, 2], bad_worker, rps=8, concurrency=2))
check("a failing worker is a count, not a crash", out["failed"] == 2 and out["done"] == 0, str(out))

empty = asyncio.run(F.run_fleet([], [], ok_worker, rps=8, concurrency=2))
check("no tokens is an empty report", empty["tokens"] == 0 and empty["per_token"] == {}, str(empty))

print("=== the fleet tool reads the same config the panel does ===")


def conf_of(**env_over) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUKECORD_")}
    env.pop("CONFIG_PATH", None)
    env.update(env_over, PYTHONIOENCODING="utf-8")
    done = subprocess.run(
        [sys.executable, "-c",
         f"import sys; sys.path.insert(0, r'{ROOT / 'tools'}'); import fleet; print(fleet.CONF)"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120,
    )
    return (done.stdout or "").strip() or (done.stderr or "").strip()[-160:]


def same_dir(got: str, want: Path) -> bool:
    """Compare as directories on disk, not as strings.

    `_conf_dir()` resolves a CONFIG_PATH, and resolving canonicalises the case
    the filesystem holds. A temp dir whose env var was spelled with different
    case therefore answers a path that looks identical and is not equal — which
    is exactly how this check passed locally and failed on the runner.
    """
    try:
        return Path(got).resolve() == want.resolve()
    except OSError:
        return False


plain = conf_of()
check("a plain checkout uses NukeBotConfig/", same_dir(plain, ROOT / "NukeBotConfig"),
      f"got {plain!r} want {str(ROOT / 'NukeBotConfig')!r}")
conf_override = conf_of(NUKECORD_CONF=str(TMP))
check("NUKECORD_CONF wins over the checkout", same_dir(conf_override, TMP),
      f"got {conf_override!r} want {str(TMP)!r}")
conf_path = conf_of(CONFIG_PATH=str(TMP / "config.json"))
check("CONFIG_PATH is enough on its own", same_dir(conf_path, TMP),
      f"got {conf_path!r} want {str(TMP)!r}")

print()
if fails:
    print(f"{fails} failure(s)")
else:
    print("failures: 0")
sys.exit(1 if fails else 0)
