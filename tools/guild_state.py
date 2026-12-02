"""
guild_state.py — read the parts of a guild the attack modules change.

    python tools/guild_state.py 123456789012345678

Uses the first bot token in the config, over REST, through the same proxy the
rest of the toolchain uses. Prints one JSON object: name, icon hash, banner,
description, member and channel and role counts. The sweep tool compares this
before and after each module, so "it said it rebranded" is never the proof —
the guild's own icon hash is.

Exit code is 0 on a clean read, 1 when the guild could not be read.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("NUKECORD_ROOT") or Path(__file__).resolve().parents[1])
from paths import conf_dir  # noqa: E402
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "functions"))

import aiohttp  # noqa: E402

from deploy import read_config  # noqa: E402

API = "https://discord.com/api/v10"
DEFAULT_GUILD = "1574582874718609468"


def token(config: Path | None = None) -> str:
    cfg = read_config(config or conf_dir() / "config.json")
    for bot in cfg.get("bots") or []:
        if str(bot.get("token") or "").strip():
            return str(bot["token"]).strip()
    raise SystemExit("no bot token in the config")


async def read(guild_id: str, config: Path | None = None) -> dict:
    headers = {"Authorization": f"Bot {token(config)}"}
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as session:
        async with session.get(f"{API}/guilds/{guild_id}?with_counts=true") as res:
            if res.status != 200:
                raise SystemExit(f"guild read refused: HTTP {res.status}")
            guild = await res.json()
        async with session.get(f"{API}/guilds/{guild_id}/channels") as res:
            channels = await res.json() if res.status == 200 else []
        async with session.get(f"{API}/guilds/{guild_id}/roles") as res:
            roles = await res.json() if res.status == 200 else []
    return {
        "name": guild.get("name"),
        "icon": guild.get("icon"),
        "description": guild.get("description") or "",
        "banner": guild.get("banner"),
        "splash": guild.get("splash"),
        "features": guild.get("features") or [],
        "verification_level": guild.get("verification_level"),
        "explicit_content_filter": guild.get("explicit_content_filter"),
        "default_notifications": guild.get("default_message_notifications"),
        "afk_timeout": guild.get("afk_timeout"),
        "preferred_locale": guild.get("preferred_locale"),
        "system_channel_flags": guild.get("system_channel_flags"),
        "premium_tier": guild.get("premium_tier"),
        "members": guild.get("approximate_member_count") or 0,
        "channels": len(channels),
        "text": len([row for row in channels if isinstance(row, dict) and row.get("type") == 0]),
        "roles": len(roles),
        # The god-role check: a role with ADMINISTRATOR that is not managed by
        # an integration is one the attack modules put there.
        "admin_roles": sorted(
            row.get("name") or "" for row in roles
            if isinstance(row, dict) and not row.get("managed")
            and (int(row.get("permissions") or 0) & 8)
        ),
    }


def main() -> int:
    args = [arg for arg in sys.argv[1:] if not arg.startswith("-")]
    guild_id = args[0] if args else DEFAULT_GUILD
    config = Path(args[1]) if len(args) > 1 else None
    try:
        print(json.dumps(asyncio.run(read(guild_id, config)), indent=2))
    except SystemExit as exc:
        print(f"error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
