"""
live_range.py — drive the real launcher against the throwaway range guild.

This is the harness for the live pass: it reads the guild the way the modules
change it, runs `tools/run_module.py` exactly as the panel does, and prints one
line of measured fact per step. Nothing here is imported by the app.

    python tools/live_range.py state
    python tools/live_range.py dm-pool "range live test — dm {i}"
    python tools/live_range.py run chaos --bots b1
    python tools/live_range.py run silent --bots b1 --set cycles=1
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from paths import conf_dir  # noqa: E402

GUILD = "1576774477264457858"
API = "https://discord.com/api/v10"


# The config directory is decided at call time, the same way every shipped tool
# decides it: a packaged install lives in APPDATA and names that in NUKECORD_CONF,
# and a harness that hard-coded %APPDATA% read an empty fleet from a checkout.
def config_path() -> pathlib.Path:
    return conf_dir() / "config.json"


def load() -> dict:
    path = config_path()
    if not path.is_file():
        raise SystemExit(f"no config at {path} — set NUKECORD_CONF or NUKECORD_DATA")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise SystemExit(f"{path} is not valid json: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{path} holds {type(data).__name__}, not an object")
    return data


def token_of(cfg: dict, index: int = 0) -> str:
    return cfg["bots"][index]["token"]


def call(tok: str, method: str, path: str, body=None, extra: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bot " + tok, "User-Agent": "nukecord-live",
               "Content-Type": "application/json"}
    if extra:
        headers.update(extra)
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def state(guild: str = GUILD) -> dict:
    cfg = load()
    tok = token_of(cfg)
    code, g = call(tok, "GET", f"/guilds/{guild}?with_counts=true")
    if code != 200:
        return {"error": code, "body": g}
    _, channels = call(tok, "GET", f"/guilds/{guild}/channels")
    _, roles = call(tok, "GET", f"/guilds/{guild}/roles")
    _, members = call(tok, "GET", f"/guilds/{guild}/members?limit=100")
    texts = [c for c in channels if c["type"] == 0]
    return {
        "name": g["name"],
        "icon": g.get("icon"),
        "owner": g.get("owner_id"),
        "members": len(members) if isinstance(members, list) else members,
        "channels": len(channels),
        "text": len(texts),
        "roles": len(roles),
        "role_names": [r["name"] for r in roles],
        "member_names": [m["user"]["username"] for m in members] if isinstance(members, list) else [],
        "threads": sum(1 for c in channels if c["type"] in (10, 11, 12)),
    }


def run(module: str, bots: str, guild: str, sets: list[str], timeout: float) -> int:
    cmd = [sys.executable, "-u", str(ROOT / "tools" / "run_module.py"),
           "--module", module, "--guild", guild, "--config", str(config_path())]
    if bots:
        cmd += ["--bots", bots]
    for pair in sets:
        cmd += ["--set", pair]
    started = time.perf_counter()
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    elapsed = time.perf_counter() - started
    print(proc.stdout.rstrip())
    if proc.stderr.strip():
        print("--- stderr ---")
        print(proc.stderr.rstrip())
    print(f"\n[harness] {module} exit {proc.returncode} in {elapsed:.1f}s")
    return proc.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["state", "run", "dm-pool", "raw", "bans", "wall",
                                       "sweep", "wipe", "burst", "reopen", "serial"])
    ap.add_argument("rest", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    rest = args.rest

    if args.action == "state":
        guild = rest[0] if rest else GUILD
        print(json.dumps(state(guild), indent=2))
        return 0

    if args.action == "wall":
        # Create channels one at a time until Discord says stop, and print what
        # it said. This is the only honest way to state the channel ceiling:
        # the retry_after Discord returns is the number the governor sees.
        cfg = load()
        tok = token_of(cfg)
        budget = int(rest[0]) if rest else 40
        made, blocked = [], None
        started = time.perf_counter()
        for i in range(budget):
            t0 = time.perf_counter()
            code, body = call(tok, "POST", f"/guilds/{GUILD}/channels",
                              {"name": f"wall-{i:03d}", "type": 0})
            dt = time.perf_counter() - t0
            if code == 201:
                made.append(body["id"])
                print(f"  {i:02d} 201 in {dt:6.2f}s  {body['name']}")
            else:
                blocked = {"at": i, "status": code, "body": body, "after": round(dt, 2)}
                print(f"  {i:02d} {code} in {dt:6.2f}s  {json.dumps(body)[:200]}")
                break
        total = time.perf_counter() - started
        print(f"\ncreated {len(made)} channel(s) in {total:.1f}s")
        if blocked:
            print("first refusal:", json.dumps(blocked)[:400])
        print("ids:", ",".join(made))
        return 0

    if args.action == "sweep":
        # Every module in one pass, in the order that leaves each one something
        # to work on, with the guild read back between steps.
        cfg = load()
        tok = token_of(cfg)
        plan = []
        i = 0
        while i < len(rest):
            plan.append(rest[i]); i += 1
        for module in plan:
            print(f"\n{'=' * 70}\n== {module}\n{'=' * 70}")
            before = state()
            print("before:", json.dumps({k: before[k] for k in ("members", "channels", "text", "roles")}))
            rc = run(module, "", GUILD, [], 300.0)
            after = state()
            print("after :", json.dumps({k: after[k] for k in ("members", "channels", "text", "roles")}))
            print(f"== {module} exit {rc}")
        return 0

    if args.action == "wipe":
        # Delete every channel in the range guild, so the next module starts
        # from an empty floor. Deletion is a separate bucket from creation, so
        # this does not spend the budget the next test measures.
        cfg = load()
        tok = token_of(cfg)
        _, channels = call(tok, "GET", f"/guilds/{GUILD}/channels")
        removed = 0
        for channel in channels:
            code, _ = call(tok, "DELETE", f"/channels/{channel['id']}")
            if code in (200, 204):
                removed += 1
        print(f"deleted {removed}/{len(channels)} channel(s)")
        return 0

    if args.action == "serial":
        # The same question as burst, asked the way the module actually asks it:
        # one create at a time, spaced by a delay. A bucket that tolerates 60
        # parallel creates and refuses the 2nd serial one is not a rate limit,
        # and knowing which one it is decides the whole create strategy.
        cfg = load()
        tok = token_of(cfg)
        budget = int(rest[0]) if rest else 20
        gap = float(rest[1]) if len(rest) > 1 else 0.25
        reason = rest[2] if len(rest) > 2 else ""
        ok = 0
        started = time.perf_counter()
        for i in range(budget):
            t0 = time.perf_counter()
            headers = {"X-Audit-Log-Reason": reason} if reason else None
            code, body = call(tok, "POST", f"/guilds/{GUILD}/channels",
                              {"name": f"serial-{i:03d}", "type": 0}, headers)
            took = time.perf_counter() - t0
            if code == 201:
                ok += 1
                print(f"  {i:3d} 201 in {took:5.2f}s")
            else:
                print(f"  {i:3d} {code} in {took:5.2f}s {json.dumps(body)[:130]}")
            time.sleep(gap)
        print(f"serial {budget} at {gap}s gap: {ok} created in "
              f"{time.perf_counter() - started:.1f}s")
        return 0

    if args.action == "burst":
        # How many creates land before Discord closes the bucket, what
        # retry_after it advertises, and how long the bucket actually stays
        # closed. The advertised number and the real one are not the same, and
        # only the real one should drive the governor.
        import concurrent.futures as cf

        cfg = load()
        tok = token_of(cfg)
        budget = int(rest[0]) if rest else 16
        workers = int(rest[1]) if len(rest) > 1 else 16
        started = time.perf_counter()

        def make(i):
            t0 = time.perf_counter()
            code, body = call(tok, "POST", f"/guilds/{GUILD}/channels",
                              {"name": f"burst-{i:03d}", "type": 0})
            return i, code, body, time.perf_counter() - t0

        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(make, range(budget)))
        ok = [r for r in results if r[1] == 201]
        bad = [r for r in results if r[1] != 201]
        print(f"burst {budget} at {workers} wide: {len(ok)} created, {len(bad)} refused "
              f"in {time.perf_counter() - started:.1f}s")
        for r in bad[:6]:
            print(f"  refused {r[1]}: {json.dumps(r[2])[:160]}")
        if not bad:
            print("no refusal — raise the budget")
            return 0
        advertised = [float((r[2] or {}).get("retry_after") or 0) for r in bad]
        print(f"advertised retry_after: min {min(advertised):.0f}s max {max(advertised):.0f}s")
        # Poll until a create lands again. 90s is enough to tell a real minute
        # from a real day.
        deadline = time.perf_counter() + 90
        while time.perf_counter() < deadline:
            code, body = call(tok, "POST", f"/guilds/{GUILD}/channels",
                              {"name": f"poll-{int(time.perf_counter()) % 100000}", "type": 0})
            elapsed = time.perf_counter() - started
            if code == 201:
                print(f"bucket reopened after {elapsed:.1f}s (advertised {max(advertised):.0f}s)")
                return 0
            print(f"  t+{elapsed:5.1f}s still closed: {json.dumps(body)[:120]}")
            time.sleep(5)
        print("still closed after 90s — a long block, not a burst")
        return 0

    if args.action == "reopen":
        # Poll the channel-create route until it opens, so the wait a closed
        # bucket actually costs is a number and not a guess.
        cfg = load()
        tok = token_of(cfg)
        limit = float(rest[0]) if rest else 300.0
        started = time.perf_counter()
        while time.perf_counter() - started < limit:
            code, body = call(tok, "POST", f"/guilds/{GUILD}/channels",
                              {"name": f"reopen-{int(time.perf_counter()) % 100000}", "type": 0})
            elapsed = time.perf_counter() - started
            if code == 201:
                print(f"reopened after {elapsed:.1f}s")
                return 0
            print(f"  t+{elapsed:6.1f}s {code} {json.dumps(body)[:110]}")
            time.sleep(15)
        print(f"still closed after {limit:.0f}s")
        return 0

    if args.action == "bans":
        cfg = load()
        code, bans = call(token_of(cfg), "GET", f"/guilds/{GUILD}/bans")
        print(code, [b["user"]["username"] for b in bans] if isinstance(bans, list) else bans)
        return 0

    if args.action == "dm-pool":
        cfg = load()
        cfg["dm_messages"] = [rest[0]] if rest else []
        config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        print("dm_messages:", cfg["dm_messages"])
        return 0

    if args.action == "raw":
        cfg = load()
        method, path = rest[0], rest[1]
        body = json.loads(rest[2]) if len(rest) > 2 else None
        print(call(token_of(cfg), method, path, body))
        return 0

    # run <module> [--bots x] [--set k=v] [--guild id] [--timeout s]
    module = rest[0]
    bots, guild, sets, timeout = "", GUILD, [], 300.0
    i = 1
    while i < len(rest):
        flag = rest[i]
        if flag == "--bots":
            bots = rest[i + 1]; i += 2
        elif flag == "--set":
            sets.append(rest[i + 1]); i += 2
        elif flag == "--guild":
            guild = rest[i + 1]; i += 2
        elif flag == "--timeout":
            timeout = float(rest[i + 1]); i += 2
        else:
            i += 1
    return run(module, bots, guild, sets, timeout)


if __name__ == "__main__":
    raise SystemExit(main())
