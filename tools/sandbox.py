"""
sandbox.py — take a guild's identity down before a destructive sweep, put it
back afterwards, and prove the two match.

    python tools/sandbox.py snapshot --guild 123 --config NukeBotConfig/live.json
    python tools/sandbox.py restore  --guild 123 --config NukeBotConfig/live.json
    python tools/sandbox.py diff     --guild 123 --config NukeBotConfig/live.json

The snapshot is a JSON file next to the config (`sandbox_<guild>.json` by
default). Restore is deliberately additive-before-subtractive: the identity and
the wanted channels/roles are written first, then anything the sweep added is
removed. If a delete fails (a channel the sweep pinned, a role above the bot)
the run reports it and keeps going, so one stubborn object cannot leave the
guild half-restored.

Exit codes: 0 clean, 1 something could not be restored (printed), 2 bad args.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rest import Client, RestError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
from paths import conf_dir  # noqa: E402
CDN = "https://cdn.discordapp.com"
ICON_SIZES = (1024, 512, 256)


def token_from(config: Path) -> str:
    env = os.environ.get("BOT_TOKEN")
    if env:
        return env.strip()
    data = json.loads(config.read_text(encoding="utf-8"))
    for bot in data.get("bots") or []:
        value = str(bot.get("token") or "").strip()
        if value:
            return value
    value = str(data.get("token") or "").strip()
    if value:
        return value
    raise SystemExit(f"no bot token in {config}")


def icon_bytes(guild_id: str, icon_hash: str | None) -> bytes | None:
    """The guild's icon at the largest size Discord will serve."""
    if not icon_hash:
        return None
    import urllib.request

    for size in ICON_SIZES:
        url = f"{CDN}/icons/{guild_id}/{icon_hash}.png?size={size}"
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:  # noqa: S310
                return resp.read()
        except Exception:
            continue
    return None


def data_uri(raw: bytes | None) -> str | None:
    if not raw:
        return None
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


async def capture(client: Client, guild: str) -> dict:
    _s, g = await client.request("GET", f"/guilds/{guild}", params={"with_counts": "true"})
    _s, channels = await client.request("GET", f"/guilds/{guild}/channels")
    _s, roles = await client.request("GET", f"/guilds/{guild}/roles")
    emojis = await client.try_request("GET", f"/guilds/{guild}/emojis") or []
    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "guild": {
            "id": g.get("id"),
            "name": g.get("name"),
            "description": g.get("description"),
            "icon": g.get("icon"),
            # The bytes, not just the hash. Discord drops an icon asset the
            # moment the guild is re-iconed, so a snapshot that stored only the
            # hash could not put the picture back - it 404s on the CDN.
            "icon_b64": data_uri(icon_bytes(str(g.get("id")), g.get("icon"))),
            "verification_level": g.get("verification_level"),
            "explicit_content_filter": g.get("explicit_content_filter"),
            "afk_timeout": g.get("afk_timeout"),
            "preferred_locale": g.get("preferred_locale"),
        },
        "channels": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "type": c.get("type"),
                "topic": c.get("topic"),
                "position": c.get("position"),
                "parent_id": c.get("parent_id"),
                "nsfw": c.get("nsfw"),
            }
            for c in sorted(channels, key=lambda c: (c.get("position") or 0))
        ],
        "roles": [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "color": r.get("color"),
                "hoist": r.get("hoist"),
                "mentionable": r.get("mentionable"),
                "permissions": r.get("permissions"),
                "position": r.get("position"),
                "managed": r.get("managed"),
            }
            for r in sorted(roles, key=lambda r: r.get("position") or 0)
        ],
        "emojis": [{"id": e.get("id"), "name": e.get("name")} for e in emojis],
    }


async def restore(client: Client, guild: str, snap: dict, *, rebuild: bool = True) -> list[str]:
    """Put the guild back. Returns the list of things that would not go back."""
    problems: list[str] = []
    want = snap["guild"]

    # Identity first: a sweep that died mid-rebrand still gets its name back.
    patch: dict = {}
    for key in ("name", "description", "verification_level",
                "explicit_content_filter", "afk_timeout", "preferred_locale"):
        if want.get(key) is not None:
            patch[key] = want[key]
    uri = want.get("icon_b64")
    if not uri:
        uri = data_uri(icon_bytes(str(want.get("id") or guild), want.get("icon")))
    if uri:
        patch["icon"] = uri
    if patch:
        try:
            await client.request("PATCH", f"/guilds/{guild}", json_body=patch)
            print(f"  identity: name={patch.get('name')!r} icon={'set' if uri else 'kept'}")
        except RestError as exc:
            problems.append(f"identity: {exc.status} {exc.payload}")

    if not rebuild:
        return problems

    # Channels: create what is missing, delete what the sweep added.
    _s, live = await client.request("GET", f"/guilds/{guild}/channels")
    live_by_name = {}
    for channel in live:
        live_by_name.setdefault(channel.get("name"), []).append(channel)
    wanted_ids = {c["id"] for c in snap["channels"]}

    for channel in snap["channels"]:
        pool = live_by_name.get(channel["name"]) or []
        keep = [c for c in pool if c["id"] in wanted_ids]
        if keep:
            print(f"  channel kept: {channel['name']}")
            continue
        if channel["type"] not in (0, 2, 4, 5):
            print(f"  channel skipped (type {channel['type']}): {channel['name']}")
            continue
        body = {"name": channel["name"], "type": channel["type"]}
        if channel.get("topic"):
            body["topic"] = channel["topic"]
        if channel.get("nsfw") is not None:
            body["nsfw"] = channel["nsfw"]
        if channel["type"] in (0, 2, 5) and channel.get("parent_id"):
            body["parent_id"] = channel["parent_id"]
        try:
            created = await client.request("POST", f"/guilds/{guild}/channels", json_body=body)
            print(f"  channel created: {channel['name']} -> {created.get('id')}")
        except RestError as exc:
            problems.append(f"channel {channel['name']}: {exc.status} {exc.payload}")

    _s, live = await client.request("GET", f"/guilds/{guild}/channels")
    for channel in live:
        if channel["id"] in wanted_ids:
            continue
        try:
            await client.request("DELETE", f"/channels/{channel['id']}")
            print(f"  channel deleted: {channel.get('name')}")
        except RestError as exc:
            problems.append(f"delete channel {channel.get('name')}: {exc.status}")

    # Roles: the @everyone role cannot be recreated, so only named roles move.
    _s, live_roles = await client.request("GET", f"/guilds/{guild}/roles")
    wanted_roles = [r for r in snap["roles"] if r["id"] != guild]
    live_names = {r.get("name") for r in live_roles}
    for role in wanted_roles:
        if role["name"] in live_names:
            continue
        try:
            await client.request("POST", f"/guilds/{guild}/roles", json_body={
                "name": role["name"],
                "color": role.get("color") or 0,
                "hoist": bool(role.get("hoist")),
                "mentionable": bool(role.get("mentionable")),
                "permissions": role.get("permissions") or "0",
            })
            print(f"  role created: {role['name']}")
        except RestError as exc:
            problems.append(f"role {role['name']}: {exc.status} {exc.payload}")

    keep_roles = {r["name"] for r in wanted_roles}
    for role in live_roles:
        if role["id"] == guild or role.get("managed") or role["name"] in keep_roles:
            continue
        try:
            await client.request("DELETE", f"/guilds/{guild}/roles/{role['id']}")
            print(f"  role deleted: {role.get('name')}")
        except RestError as exc:
            problems.append(f"delete role {role.get('name')}: {exc.status}")

    # Emojis: leftovers from a sweep eat the slot budget.
    want_emoji = {e["name"] for e in snap.get("emojis") or []}
    live_emojis = await client.try_request("GET", f"/guilds/{guild}/emojis") or []
    for emoji in live_emojis:
        if emoji.get("name") in want_emoji:
            continue
        try:
            await client.request("DELETE", f"/guilds/{guild}/emojis/{emoji['id']}")
            print(f"  emoji deleted: {emoji.get('name')}")
        except RestError as exc:
            problems.append(f"delete emoji {emoji.get('name')}: {exc.status}")

    return problems


def compare(snap: dict, now: dict) -> list[str]:
    """The differences that matter for 'is the sandbox back'."""
    diffs: list[str] = []
    for key in ("name", "description"):
        if snap["guild"].get(key) != now["guild"].get(key):
            diffs.append(f"{key}: {snap['guild'].get(key)!r} -> {now['guild'].get(key)!r}")
    # A re-upload produces a different hash for the same picture, so the icon
    # is reported separately instead of failing the whole comparison.
    if snap["guild"].get("icon") != now["guild"].get("icon"):
        if snap["guild"].get("icon_b64"):
            diffs.append(
                "icon: re-uploaded (hash changed, bytes came from the snapshot)"
            )
    want_channels = sorted(c["name"] for c in snap["channels"])
    have_channels = sorted(c["name"] for c in now["channels"])
    if want_channels != have_channels:
        diffs.append(f"channels: {want_channels} -> {have_channels}")
    want_roles = sorted(r["name"] for r in snap["roles"])
    have_roles = sorted(r["name"] for r in now["roles"])
    if want_roles != have_roles:
        diffs.append(f"roles: {want_roles} -> {have_roles}")
    want_emoji = sorted(e["name"] for e in snap.get("emojis") or [])
    have_emoji = sorted(e["name"] for e in now.get("emojis") or [])
    if want_emoji != have_emoji:
        diffs.append(f"emojis: {want_emoji} -> {have_emoji}")
    return diffs


async def main() -> int:
    ap = argparse.ArgumentParser(description="snapshot and restore a sandbox guild")
    ap.add_argument("action", choices=("snapshot", "restore", "diff"))
    ap.add_argument("--guild", required=True)
    ap.add_argument("--config", default=str(conf_dir() / "config.json"))
    ap.add_argument("--file", default=None, help="snapshot path (default sandbox_<guild>.json)")
    ap.add_argument("--identity-only", action="store_true",
                    help="restore only the name/description/icon, leave channels alone")
    args = ap.parse_args()

    config = Path(args.config)
    if not config.is_file():
        print(f"no config at {config}")
        return 2
    path = Path(args.file) if args.file else config.parent / f"sandbox_{args.guild}.json"

    async with Client(token_from(config), label="sandbox", rps=5, is_bot=True) as client:
        if args.action == "snapshot":
            snap = await capture(client, args.guild)
            path.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"guild    : {snap['guild']['name']!r} ({snap['guild']['id']})")
            print(f"icon     : {snap['guild']['icon']}")
            print(f"channels : {[c['name'] for c in snap['channels']]}")
            print(f"roles    : {[r['name'] for r in snap['roles']]}")
            print(f"emojis   : {[e['name'] for e in snap['emojis']]}")
            print(f"wrote {path}")
            return 0

        if not path.is_file():
            print(f"no snapshot at {path} — run snapshot first")
            return 2
        snap = json.loads(path.read_text(encoding="utf-8"))

        if args.action == "diff":
            now = await capture(client, args.guild)
            diffs = compare(snap, now)
            for line in diffs:
                print("  " + line)
            print("match" if not diffs else f"{len(diffs)} difference(s)")
            return 0 if not diffs else 1

        print(f"restoring {snap['guild']['name']!r} from {path}")
        problems = await restore(client, args.guild, snap, rebuild=not args.identity_only)
        now = await capture(client, args.guild)
        diffs = compare(snap, now)
        for line in problems:
            print("  !! " + line)
        for line in diffs:
            print("  diff " + line)
        if problems or diffs:
            return 1
        print("restored — snapshot and live guild match")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
