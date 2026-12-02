"""
invite.py — put the whole fleet into a guild from one command.

A bot token cannot add itself to a server. Joining is an OAuth2 grant, and the
grant is made by a logged-in *account*, not by the bot. So the batch path is:
drive `POST /oauth2/authorize` with a user session token, once per bot, and
that is exactly what the Discord client does when you click Authorize.

    python tools/invite.py                       # fleet -> locked guild
    python tools/invite.py --guild 1234567890    # pick the target at runtime
    python tools/invite.py --dry-run             # show the plan, touch nothing
    python tools/invite.py --bot b3              # single bot

Per-bot failures are recorded and skipped; the batch always runs to the end and
prints a table. A dead token in slot three must not cost you slots four and five.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rest import Client, RestError  # noqa: E402
from paths import conf_dir, dicts as _dicts, object_of, text as _text  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONF = conf_dir()


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------
def config_path() -> Path:
    """config.json in the config directory the shell chose, not the checkout."""
    return Path(os.environ["CONFIG_PATH"]) if os.environ.get("CONFIG_PATH") else CONF / "config.json"


def load_cfg() -> dict:
    """The config as a dict. Refuses by name; never raises a bare JSON error.

    This used to be `json.loads(path.read_text())` with no guard, so a hand-edited
    file with a trailing comma answered a traceback from `amain()` and the
    operator had no idea which file was wrong. A non-object (`[]`, `"x"`) is the
    same failure one step later: `cfg.get` does not exist on a list.
    """
    path = config_path()
    if not path.is_file():
        raise SystemExit(f"{path} missing — run tools/wire_bots.py")
    try:
        # utf-8-sig: a BOM from a hand edit is not a reason to refuse to grant.
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise SystemExit(f"{path} is not readable: {exc}") from exc
    except ValueError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise SystemExit(f"{path} must be a JSON object, found {type(loaded).__name__}")
    return loaded


def load_operator(cfg: dict) -> str:
    """The account that performs the grant. Bot tokens cannot do this."""
    valid = _dicts(object_of(CONF / "harvest.json").get("valid"))
    # A half-written harvest file is not a reason to stop: config may still carry
    # an operator token, and both sources are optional.
    if valid:
        for entry in valid:
            token = _text(entry.get("token"))
            validation = entry.get("validation")
            if token and not (validation if isinstance(validation, dict) else {}).get("bot"):
                return token
    token = _text(cfg.get("operator_token"))
    if token:
        return token
    raise SystemExit("no operator (user) token — run tools/harvest.py first")


def fleet(cfg: dict) -> list[dict]:
    out = []
    # The index in the fallback name is the row's position in the file, so a row
    # that is not an object is skipped without renumbering the ones after it.
    rows = cfg.get("bots")
    for index, bot in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(bot, dict):
            continue
        token = _text(bot.get("token"))
        if not token:
            continue
        out.append(
            {
                "name": _text(bot.get("name")) or f"bot{index}",
                "token": token,
                # application_id is what the grant needs; bot_id is what the
                # older GUI validate path wrote and holds the same value.
                "app_id": _text(bot.get("application_id") or bot.get("bot_id")) or None,
            }
        )
    return out



# --------------------------------------------------------------------------
# grant
# --------------------------------------------------------------------------
@dataclass
class Outcome:
    name: str
    status: str
    detail: str = ""
    ms: int = 0


async def grant(operator: Client, guild_id: str, channel_id: str | None, bot: dict) -> Outcome:
    started = time.perf_counter()
    app_id = bot["app_id"]
    if not app_id:
        return Outcome(bot["name"], "SKIP", "no application_id in config")

    body = {
        "authorize": True,
        "guild_id": guild_id,
        "permissions": "8",
        "integration_type": 0,
    }
    if channel_id:
        body["location_context"] = {"guild_id": guild_id, "channel_id": channel_id}

    # No `response_type`: this is an install grant, not a code exchange. With
    # `response_type=code` Discord demands a registered `redirect_uri` and these
    # apps have none. Success answers `location: .../oauth2/authorized`.
    params = {"client_id": app_id, "scope": "bot applications.commands"}

    try:
        status, payload = await operator.request(
            "POST",
            "/oauth2/authorize",
            params=params,
            json_body=body,
            attempts=3,
        )
    except RestError as exc:
        ms = round((time.perf_counter() - started) * 1000)
        hint = ""
        if exc.status == 403:
            hint = "operator lacks Manage Server on that guild"
        elif exc.status == 400:
            hint = str(exc.payload)[:120]
        return Outcome(bot["name"], f"FAIL {exc.status}", hint or str(exc.payload)[:120], ms)
    except Exception as exc:  # noqa: BLE001 - one bot's dead socket is one row
        # The batch promises that a bad slot never costs the ones after it.
        # A connection reset, a DNS blip or a body that is not JSON raised past
        # the RestError handler and took the rest of the fleet with it.
        ms = round((time.perf_counter() - started) * 1000)
        return Outcome(bot["name"], "FAIL", f"{type(exc).__name__}: {exc}"[:120], ms)

    ms = round((time.perf_counter() - started) * 1000)
    location = ""
    if isinstance(payload, dict):
        location = str(payload.get("location") or "")
    elif isinstance(payload, str):
        location = payload
    ok = "oauth2/authorized" in location
    return Outcome(bot["name"], "OK" if ok else "REJECTED", location[:110], ms)


async def confirm(operator: Client, guild_id: str, bots: list[dict]) -> dict[str, bool]:
    """A grant can answer OK and still be pending; the guild list is truth."""
    guilds = _dicts(await operator.guilds())
    if not any(_text(g.get("id")) == guild_id for g in guilds):
        return {bot["name"]: False for bot in bots}

    present: dict[str, bool] = {}
    for bot in bots:
        app_id = bot["app_id"]
        if not app_id:
            present[bot["name"]] = False
            continue
        # The bot's own token can read its guilds; ask the bot directly.
        try:
            async with Client(bot["token"], label=bot["name"], rps=3) as client:
                await client.identify()
                mine = _dicts(await client.guilds())
                present[bot["name"]] = any(_text(g.get("id")) == guild_id for g in mine)
        except Exception:
            present[bot["name"]] = False
    return present


# --------------------------------------------------------------------------
# entry
# --------------------------------------------------------------------------
async def amain() -> int:
    ap = argparse.ArgumentParser(description="batch-invite the fleet")
    ap.add_argument("--guild", default=None, help="target guild id (defaults to the lock)")
    ap.add_argument("--bot", default=None, help="only this bot name")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_cfg()
    bots = fleet(cfg)
    if not bots:
        raise SystemExit("no bots configured")

    if args.bot:
        bots = [b for b in bots if b["name"].lower() == args.bot.lower()]
        if not bots:
            raise SystemExit(f"no bot named {args.bot!r}")

    guild_id = _text(args.guild) or ""
    if not guild_id:
        lock = CONF / "sandbox_lock.json"
        if not lock.is_file():
            raise SystemExit("pass --guild <id>")
        guild_id = _text(object_of(lock).get("guild_id"))
        if not guild_id:
            raise SystemExit(f"{lock} has no guild_id — pass --guild <id>")

    # The dry-run is the "touch nothing" mode: it prints the plan and never
    # opens a socket. Asking for an operator token first meant the one command
    # you can run without credentials demanded one, and refused before printing
    # a single line. A guild name stays unresolved here and is said so out loud.
    if args.dry_run:
        print("operator : not used (dry run)")
        print(f"guild    : {guild_id}" + ("" if guild_id.isdigit() else "  (resolved at run time)"))
        print(f"bots     : {len(bots)}")
        print()
        for bot in bots:
            print(f"  would grant {bot['name']:<24} app={bot['app_id']}")
        return 0

    operator_token = load_operator(cfg)

    # Accept a guild name as well as an id; resolve it against the operator's
    # own guild list so the target can be chosen at run time.
    if not guild_id.isdigit():
        async with Client(operator_token, label="resolve", rps=3) as resolver:
            await resolver.identify()
            guilds = _dicts(await resolver.guilds())
        wanted = guild_id.lower()
        matches = [g for g in guilds if _text(g.get("name")).lower() == wanted]
        if not matches:
            matches = [g for g in guilds if wanted in _text(g.get("name")).lower()]
        if len(matches) != 1:
            names = [_text(g.get("name")) for g in (matches or guilds)]
            raise SystemExit(f"guild {guild_id!r} matched {len(matches)}: {names}")
        guild_id = _text(matches[0].get("id"))
        if not guild_id:
            raise SystemExit("resolved guild has no id in the operator's list")

    print(f"operator : user session")
    print(f"guild    : {guild_id}")
    print(f"bots     : {len(bots)}")
    print()

    async with Client(operator_token, label="operator", rps=3, concurrency=2) as operator:
        me = await operator.identify()
        if me.get("_is_bot"):
            raise SystemExit("operator token is a bot — grants need a user session")
        print(f"authenticated as {me.get('username')}\n")

        # try_request, not request: a guild the operator cannot see answers 403
        # or 404, and that is a sentence, not a traceback three frames deep.
        guild = await operator.try_request("GET", f"/guilds/{guild_id}")
        guild = guild if isinstance(guild, dict) else {}
        guild_name = _text(guild.get("name")) or "unknown (operator cannot read this guild)"
        channel_id = None
        channels = _dicts(await operator.try_request("GET", f"/guilds/{guild_id}/channels"))
        text = [_text(c.get("id")) for c in channels if c.get("type") == 0]
        text = [cid for cid in text if cid]
        if text:
            channel_id = text[0]

        print(f"target   : {guild_name!r}\n")

        outcomes: list[Outcome] = []
        for bot in bots:
            outcome = await grant(operator, guild_id, channel_id, bot)
            outcomes.append(outcome)
            print(f"  {outcome.name:<24} {outcome.status:<10} {outcome.ms:>5}ms  {outcome.detail}")

        print("\nconfirming against each bot's own guild list…")
        present = await confirm(operator, guild_id, bots)

    print()
    header = f"{'bot':<24} {'grant':<10} {'in guild':<9} note"
    print(header)
    print("-" * len(header))
    failures = 0
    for outcome in outcomes:
        inside = present.get(outcome.name)
        if not inside:
            failures += 1
        print(
            f"{outcome.name:<24} {outcome.status:<10} "
            f"{('yes' if inside else 'NO'):<9} {outcome.detail}"
        )

    print()
    joined = sum(1 for v in present.values() if v)
    print(f"{joined}/{len(bots)} confirmed in {guild_id}")
    if failures:
        print("failed bots were skipped, not retried — fix the token or permission and rerun")

    out = CONF / f"invite_{int(time.time())}.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    "guild": guild_id,
                    "outcomes": [o.__dict__ for o in outcomes],
                    "present": present,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"report {out}")
    except OSError as exc:
        # The grants already happened; a report that cannot be written is a
        # missing file, not a failed batch. Say where it would have gone.
        print(f"report could not be written to {out}: {exc}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
