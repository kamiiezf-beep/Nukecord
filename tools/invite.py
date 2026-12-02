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
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rest import Client, RestError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONF = ROOT / "NukeBotConfig"


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------
def load_cfg() -> dict:
    path = CONF / "config.json"
    if not path.is_file():
        raise SystemExit("NukeBotConfig/config.json missing — run tools/wire_bots.py")
    # utf-8-sig: a BOM from a hand edit is not a reason to refuse to grant.
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_operator(cfg: dict) -> str:
    """The account that performs the grant. Bot tokens cannot do this."""
    harvest = CONF / "harvest.json"
    if harvest.is_file():
        try:
            data = json.loads(harvest.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            # A half-written harvest file is not a reason to stop: config may
            # still carry an operator token, and both sources are optional.
            data = {}
        valid = data.get("valid") if isinstance(data, dict) else None
        for entry in valid if isinstance(valid, list) else []:
            if not isinstance(entry, dict):
                continue
            token = str(entry.get("token") or "").strip()
            validation = entry.get("validation")
            if token and not (validation if isinstance(validation, dict) else {}).get("bot"):
                return token
    token = str(cfg.get("operator_token") or "").strip()
    if token:
        return token
    raise SystemExit("no operator (user) token — run tools/harvest.py first")


def fleet(cfg: dict) -> list[dict]:
    out = []
    for index, bot in enumerate(cfg.get("bots") or []):
        if not isinstance(bot, dict):
            continue
        token = str(bot.get("token") or "").strip()
        if not token:
            continue
        out.append(
            {
                "name": bot.get("name") or f"bot{index}",
                "token": token,
                # application_id is what the grant needs; bot_id is what the
                # older GUI validate path wrote and holds the same value.
                "app_id": str(bot.get("application_id") or bot.get("bot_id") or "").strip()
                or None,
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
    guilds = await operator.guilds()
    if not any(str(g.get("id") or "") == guild_id for g in guilds):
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
                mine = await client.guilds()
                present[bot["name"]] = any(str(g.get("id") or "") == guild_id for g in mine)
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

    guild_id = args.guild or ""
    if not guild_id:
        lock = CONF / "sandbox_lock.json"
        if not lock.is_file():
            raise SystemExit("pass --guild <id>")
        try:
            locked = json.loads(lock.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"sandbox_lock.json is not readable JSON: {exc}") from exc
        # A hand-edited lock can carry the id as a number, and an int has no
        # .isdigit(); the grant endpoint takes the id in the path either way.
        guild_id = str((locked if isinstance(locked, dict) else {}).get("guild_id") or "")
        if not guild_id:
            raise SystemExit("sandbox_lock.json has no guild_id — pass --guild <id>")

    operator_token = load_operator(cfg)

    # Accept a guild name as well as an id; resolve it against the operator's
    # own guild list so the target can be chosen at run time.
    if not guild_id.isdigit():
        async with Client(operator_token, label="resolve", rps=3) as resolver:
            await resolver.identify()
            guilds = await resolver.guilds()
        matches = [g for g in guilds if g["name"].lower() == guild_id.lower()]
        if not matches:
            matches = [g for g in guilds if guild_id.lower() in g["name"].lower()]
        if len(matches) != 1:
            names = [g["name"] for g in matches] or [g["name"] for g in guilds]
            raise SystemExit(f"guild {guild_id!r} matched {len(matches)}: {names}")
        guild_id = matches[0]["id"]

    print(f"operator : user session")
    print(f"guild    : {guild_id}")
    print(f"bots     : {len(bots)}")
    print()

    if args.dry_run:
        for bot in bots:
            print(f"  would grant {bot['name']:<24} app={bot['app_id']}")
        return 0

    async with Client(operator_token, label="operator", rps=3, concurrency=2) as operator:
        me = await operator.identify()
        if me.get("_is_bot"):
            raise SystemExit("operator token is a bot — grants need a user session")
        print(f"authenticated as {me.get('username')}\n")

        _status, guild = await operator.request("GET", f"/guilds/{guild_id}")
        channel_id = None
        channels = await operator.try_request("GET", f"/guilds/{guild_id}/channels") or []
        text = [c for c in channels if c.get("type") == 0]
        if text:
            channel_id = text[0]["id"]

        print(f"target   : {guild.get('name')!r}\n")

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
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
