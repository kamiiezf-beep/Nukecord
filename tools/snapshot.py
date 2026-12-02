"""
snapshot.py — capture the pre-test state of the target guild and write the
identity lock that destructive phases must match before they run.

The lock exists so a stale config, a mistyped id, or a token swap can never
point the full pipeline at a guild that is not the one that was vetted.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rest import Client, RestError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
from paths import conf_dir  # noqa: E402
CONF = conf_dir()
TARGET_NAME = "Ollie's Sandbox"


def _token() -> str:
    harvest = CONF / "harvest.json"
    if harvest.is_file():
        data = json.loads(harvest.read_text(encoding="utf-8"))
        valid = data.get("valid") or data.get("unique_valid") or []
        if valid:
            return valid[0]["token"]
    raise SystemExit("no harvested token — run tools/harvest.py first")


def _shape_guild(g: dict) -> dict:
    return {
        "id": g.get("id"),
        "name": g.get("name"),
        "owner_id": g.get("owner_id"),
        "icon": g.get("icon"),
        "banner": g.get("banner"),
        "splash": g.get("splash"),
        "description": g.get("description"),
        "verification_level": g.get("verification_level"),
        "explicit_content_filter": g.get("explicit_content_filter"),
        "default_message_notifications": g.get("default_message_notifications"),
        "afk_timeout": g.get("afk_timeout"),
        "premium_tier": g.get("premium_tier"),
        "features": g.get("features"),
        "approximate_member_count": g.get("approximate_member_count"),
        "approximate_presence_count": g.get("approximate_presence_count"),
    }


def _shape_channel(c: dict) -> dict:
    return {
        "id": c.get("id"),
        "name": c.get("name"),
        "type": c.get("type"),
        "position": c.get("position"),
        "parent_id": c.get("parent_id"),
        "topic": c.get("topic"),
        "nsfw": c.get("nsfw"),
        "rate_limit_per_user": c.get("rate_limit_per_user"),
        "permission_overwrites": len(c.get("permission_overwrites") or []),
    }


def _shape_role(r: dict) -> dict:
    return {
        "id": r.get("id"),
        "name": r.get("name"),
        "position": r.get("position"),
        "color": r.get("color"),
        "hoist": r.get("hoist"),
        "mentionable": r.get("mentionable"),
        "managed": r.get("managed"),
        "permissions": r.get("permissions"),
    }


async def main() -> int:
    CONF.mkdir(parents=True, exist_ok=True)
    token = _token()

    async with Client(token, label="snapshot", rps=5) as client:
        me = await client.identify()
        print(f"identity : {me.get('username')} ({me.get('id')})  bot={me.get('_is_bot')}")

        guilds = await client.guilds()
        matches = [g for g in guilds if g["name"] == TARGET_NAME]
        if not matches:
            loose = [g for g in guilds if TARGET_NAME.lower() in g["name"].lower()]
            if len(loose) != 1:
                print(f"no single guild named {TARGET_NAME!r}; found {[g['name'] for g in loose]}")
                return 2
            matches = loose

        gid = matches[0]["id"]
        names = {g["id"]: g["name"] for g in guilds}
        print(f"target   : {names[gid]!r} ({gid})")

        _st, guild = await client.request("GET", f"/guilds/{gid}", params={"with_counts": "true"})
        _st, channels = await client.request("GET", f"/guilds/{gid}/channels")
        _st, roles = await client.request("GET", f"/guilds/{gid}/roles")
        _st, emojis = await client.request("GET", f"/guilds/{gid}/emojis")
        _st, stickers = await client.request("GET", f"/guilds/{gid}/stickers")
        invites = await client.try_request("GET", f"/guilds/{gid}/invites") or []
        webhooks = await client.try_request("GET", f"/guilds/{gid}/webhooks") or []

        members: list | None = None
        try:
            members = await client.try_request(
                "GET", f"/guilds/{gid}/members", params={"limit": "1000"}
            )
        except RestError as exc:
            print(f"member list: unavailable ({exc.status}) — user token cannot read it")
        if members is not None:
            print(f"member list: {len(members)} returned")

        snapshot = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "identity": {
                "id": me.get("id"),
                "username": me.get("username"),
                "global_name": me.get("global_name"),
                "is_bot": me.get("_is_bot"),
                "mfa": me.get("mfa_enabled"),
                "verified": me.get("verified"),
            },
            "guild": _shape_guild(guild),
            "channels": [_shape_channel(c) for c in channels],
            "roles": [_shape_role(r) for r in roles],
            "emojis": [
                {"id": e.get("id"), "name": e.get("name"), "animated": e.get("animated")}
                for e in emojis
            ],
            "stickers": [
                {"id": s.get("id"), "name": s.get("name")} for s in stickers
            ],
            "invites": [
                {"code": i.get("code"), "uses": i.get("uses"), "max_uses": i.get("max_uses")}
                for i in invites
            ],
            "webhooks": [
                {"id": w.get("id"), "name": w.get("name"), "channel_id": w.get("channel_id")}
                for w in webhooks
            ],
            "member_list_available": members is not None,
            "member_sample": [
                {"id": m["user"]["id"], "username": m["user"]["username"]}
                for m in (members or [])
            ][:200],
        }

        out = CONF / "sandbox_before.json"
        out.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")

        lock = {
            "guild_id": gid,
            "guild_name": guild.get("name"),
            "identity_id": me.get("id"),
            "identity_is_bot": me.get("_is_bot"),
            "locked_at": snapshot["captured_at"],
            "channels": len(channels),
            "roles": len(roles),
            "emojis": len(emojis),
            "invites": len(invites),
            "webhooks": len(webhooks),
            "member_list_available": members is not None,
        }
        lock_path = CONF / "sandbox_lock.json"
        lock_path.write_text(json.dumps(lock, indent=2), encoding="utf-8")

        print()
        print(f"channels : {len(channels)}")
        for c in channels:
            print(f"   [{c['type']}] {c['name']}")
        print(f"roles    : {len(roles)}")
        for r in roles:
            print(f"   {r['name']} pos={r['position']} managed={r.get('managed')}")
        print(f"emojis   : {len(emojis)}")
        print(f"invites  : {len(invites)}")
        print(f"webhooks : {len(webhooks)}")
        print()
        print(f"wrote {out}")
        print(f"wrote {lock_path}")
        print(f"stats    : {client.stats.as_dict()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
