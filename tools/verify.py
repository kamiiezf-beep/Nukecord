"""
verify.py — connect one bot, look at the guild, report what is actually there.

The pipeline prints what it *tried*. This prints what Discord *has*: the guild
name, whether the icon and about text landed, how many channels exist, whether
the topics match, how many roles the fleet made, and how many of the most recent
messages carry an `@everyone`/`@here` ping flag. That is the difference between
"the run exited 0" and "the run did the thing".

    python tools/verify.py --guild 1574582874718609468
    python tools/verify.py --guild ... --expect-channels 250 --json

Exit code 0 = every supplied expectation held. 1 = at least one did not, or the
bot could not see the guild. Nothing here writes; it only reads.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "functions"))

import deploy  # noqa: E402
from core import client_proxy  # noqa: E402

SAMPLE_PER_CHANNEL = 5
MAX_CHANNELS_SAMPLED = 60


def _facts(guild) -> dict:
    channels = list(guild.channels)
    text = [c for c in channels if str(getattr(c, "type", "")) in ("text", "news")]
    threads = list(getattr(guild, "threads", ()))
    topics = [c.topic for c in text if getattr(c, "topic", None)]
    return {
        "id": str(guild.id),
        "name": guild.name,
        "description": guild.description or "",
        "features": sorted(guild.features),
        "icon": bool(guild.icon),
        "channels": len(channels),
        "text_channels": len(text),
        "threads": len(threads),
        "roles": len(guild.roles),
        "roles_named": [role.name for role in guild.roles][:25],
        "members": guild.member_count or len(guild.members),
        "topics": len(topics),
        "topic_sample": topics[:3],
    }


async def _sample_messages(guild, bot) -> dict:
    """Read the tail of a sample of channels and count what actually landed.

    Pings are the claim a nuke makes; attachments and webhook posts are the
    parts that only exist if the engine sent them, so the sample counts those
    too and the panel can show the difference.
    """
    text = [c for c in guild.channels if str(getattr(c, "type", "")) == "text"]
    text = [c for c in text if c.permissions_for(guild.me).read_message_history]
    scanned = text[:MAX_CHANNELS_SAMPLED]
    messages = 0
    pings = 0
    ours = 0
    attachments = 0
    with_files = 0
    webhooks = 0
    failures = 0
    for channel in scanned:
        try:
            async for message in channel.history(limit=SAMPLE_PER_CHANNEL):
                messages += 1
                if message.author.id == bot.user.id:
                    ours += 1
                if getattr(message, "mention_everyone", False):
                    pings += 1
                files = len(getattr(message, "attachments", ()) or ())
                attachments += files
                if files:
                    with_files += 1
                if getattr(message, "webhook_id", None):
                    webhooks += 1
        except Exception:
            failures += 1
    return {
        "sampled_channels": len(scanned),
        "sampled_messages": messages,
        "sampled_pings": pings,
        "sampled_attachments": attachments,
        "sampled_messages_with_files": with_files,
        "sampled_webhook_messages": webhooks,
        "sampled_from_this_bot": ours,
        "sample_failures": failures,
    }


def _compare(facts: dict, args, messages: dict | None = None) -> list[str]:
    problems: list[str] = []
    messages = messages or {}
    if args.expect_channels is not None and facts["channels"] < args.expect_channels:
        problems.append(
            f"channels {facts['channels']} < expected {args.expect_channels}"
        )
    if args.expect_name and facts["name"] != args.expect_name:
        problems.append(f"name {facts['name']!r} != {args.expect_name!r}")
    if args.expect_description and facts["description"] != args.expect_description:
        # Without the COMMUNITY feature Discord accepts the description edit and
        # stores nothing. That is a guild limitation, not a failed run.
        if "COMMUNITY" in facts.get("features", []):
            problems.append("description did not match")
    if args.expect_icon and not facts["icon"]:
        problems.append("no guild icon")
    if args.expect_topics and facts["topics"] == 0:
        problems.append("no channel topics")
    if args.expect_roles is not None and facts["roles"] < args.expect_roles:
        problems.append(f"roles {facts['roles']} < expected {args.expect_roles}")
    if getattr(args, "expect_attachments", None) is not None:
        if messages.get("sampled_attachments", 0) < args.expect_attachments:
            problems.append(
                f"attachments {messages.get('sampled_attachments', 0)} < "
                f"expected {args.expect_attachments}"
            )
    if getattr(args, "expect_webhook_messages", None) is not None:
        if messages.get("sampled_webhook_messages", 0) < args.expect_webhook_messages:
            problems.append(
                f"webhook messages {messages.get('sampled_webhook_messages', 0)} < "
                f"expected {args.expect_webhook_messages}"
            )
    return problems


async def _probe(token: str, guild_id: str, timeout: float) -> dict:
    """One bot, one look. Returns facts or the reason it could not see the guild."""
    import discord

    client = discord.Client(intents=discord.Intents.all(), proxy=client_proxy())
    result: dict = {"guild": guild_id, "bot": None, "facts": None, "messages": None}
    done = asyncio.Event()

    @client.event
    async def on_ready() -> None:
        try:
            guild = client.get_guild(int(guild_id)) if guild_id else (
                client.guilds[0] if client.guilds else None
            )
            if guild is None:
                result["error"] = "guild not visible to this bot"
                return
            result["bot"] = str(client.user)
            result["facts"] = _facts(guild)
            result["messages"] = await _sample_messages(guild, client)
        except Exception as exc:  # noqa: BLE001 - report, never crash the harness
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            done.set()

    task = asyncio.create_task(client.start(token))
    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        result["error"] = "timed out connecting"
    finally:
        await client.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return result


async def run(args) -> int:
    cfg = deploy.read_config(args.config)
    bots = deploy.bot_roster(cfg)
    if not bots:
        print(json.dumps({"error": "no bots in config"}))
        return 1

    # The roster is positional, so bots[0] is not necessarily in the guild. A
    # verify that reads from the wrong bot reports "guild not visible" and the
    # loop heals a guild that was never broken, so walk the roster until one
    # bot can actually see it.
    order = [bot for bot in bots if not args.bot or bot["key"] == args.bot] or bots
    per_bot = max(8.0, min(20.0, args.timeout / max(1, len(order)) * 2))
    # args.timeout is the ceiling for the whole read-back, not for one bot. The
    # panel kills this child at that mark, so a sweep that spent its full 20 s on
    # each of four bots ran 80 s and came back as "timed out after 45s" with no
    # answer about any of them. Each attempt now gets what is left of the budget.
    deadline = time.monotonic() + max(1.0, float(args.timeout))
    result: dict = {"guild": args.guild, "bot": None, "facts": None, "messages": None}
    misses: list[str] = []
    for bot in order:
        left = deadline - time.monotonic()
        if left < 0.5:
            misses.append(f"{bot['key']} {bot['name']}: out of time")
            continue
        attempt = await _probe(bot["token"], args.guild, min(per_bot, left))
        if attempt.get("facts"):
            attempt["bot_key"] = bot["key"]
            result = attempt
            break
        misses.append(f"{bot['key']} {bot['name']}: {attempt.get('error') or 'no facts'}")
    else:
        result["error"] = "no bot could see the guild — " + "; ".join(misses[:4])

    problems: list[str] = []
    if result.get("facts"):
        problems = _compare(result["facts"], args, result.get("messages"))
    result["problems"] = problems
    result["ok"] = not problems and "error" not in result

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        facts = result.get("facts") or {}
        print(f"bot       : {result.get('bot')}")
        print(f"guild     : {facts.get('name')} ({facts.get('id')})")
        print(f"description: {facts.get('description')!r}")
        print(f"icon      : {facts.get('icon')}")
        print(f"channels  : {facts.get('channels')} ({facts.get('text_channels')} text, "
              f"{facts.get('threads')} threads)")
        print(f"roles     : {facts.get('roles')}")
        print(f"topics    : {facts.get('topics')} {facts.get('topic_sample')}")
        messages = result.get("messages") or {}
        print(f"sample    : {messages.get('sampled_messages')} msgs from "
              f"{messages.get('sampled_channels')} channels, "
              f"{messages.get('sampled_pings')} ping-flagged, "
              f"{messages.get('sampled_attachments')} attachments in "
              f"{messages.get('sampled_messages_with_files')} messages, "
              f"{messages.get('sampled_webhook_messages')} webhook posts")
        if result.get("error"):
            print(f"error     : {result['error']}")
        for problem in problems:
            print(f"PROBLEM   : {problem}")
        print("verdict   : " + ("ok" if result["ok"] else "not ok"))
    return 0 if result["ok"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="read back the guild and compare")
    ap.add_argument("--config", default=None)
    ap.add_argument("--guild", default="")
    ap.add_argument("--bot", default="", help="pin one roster key, e.g. b2")
    ap.add_argument("--expect-channels", type=int, default=None)
    ap.add_argument("--expect-name", default="")
    ap.add_argument("--expect-description", default="")
    ap.add_argument("--expect-icon", action="store_true")
    ap.add_argument("--expect-topics", action="store_true")
    ap.add_argument("--expect-roles", type=int, default=None)
    ap.add_argument("--expect-attachments", type=int, default=None,
                    help="at least this many attachments in the sampled messages")
    ap.add_argument("--expect-webhook-messages", type=int, default=None,
                    help="at least this many webhook posts in the sample")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--timeout", type=float, default=45.0)
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
