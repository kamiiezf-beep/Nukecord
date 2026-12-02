"""
purge.py — wipe, rebrand, ban wave, lockdown.

Order matters: channels first so nobody can talk, rebrand second so the
guild identity is gone before the ban wave, bans third, lockdown last so
every channel or member created afterwards is handled immediately.
"""

from __future__ import annotations

import asyncio
import os

import discord

from core import (
    all_members,
    bind_client,
    bounded_map,
    call,
    channel_snapshot,
    FAILED,
    in_scope,
    log,
    RATELIMIT_WAIT,
    refresh_channels,
    report_giveups,
    scope_line,
    target_guilds,
    undeletable_channel_ids,
)
from settings import (
    TOKEN,
    ban_member,
    describe_speed,
    get_server_name,
    keep_branding,
    load_guild_icon,
    speed_float,
    speed_knob,
)

TAG = "[PURGE]"
SERVER_NAME = get_server_name()
intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


def _cycles(key: str) -> int:
    """0 means the lockdown never stops; anything else is a bounded pass."""
    try:
        return max(0, int(str(os.environ.get(key) or "0").strip() or 0))
    except ValueError:
        return 0


LOCKDOWN_CYCLES = _cycles("LOCKDOWN_CYCLES")


async def rebrand(guild: discord.Guild) -> bool:
    if keep_branding():
        log(TAG, "branding kept — keep_branding is on")
        return False
    icon = load_guild_icon("purge.png")
    kwargs: dict = {"name": SERVER_NAME, "description": ""}
    if icon:
        kwargs["icon"] = icon
    result = await call(lambda: guild.edit(**kwargs), label=TAG)
    if result is FAILED:
        # description is community-only; retry without it.
        fallback: dict = {"name": SERVER_NAME}
        if icon:
            fallback["icon"] = icon
        result = await call(lambda: guild.edit(**fallback), label=TAG)
    if result is not FAILED:
        log(TAG, "rebranded")
        return True
    log(TAG, "rebrand failed")
    return False


def protected_ids(guild: discord.Guild) -> set[int]:
    """The shared list, named locally so the call sites read short."""
    return undeletable_channel_ids(guild)


async def wipe(guild: discord.Guild) -> int:
    await refresh_channels(guild, TAG)
    keep = protected_ids(guild)
    channels = [channel for channel in channel_snapshot(guild) if channel.id not in keep]
    held = len(channel_snapshot(guild)) - len(channels)
    if held:
        log(TAG, f"{held} channel(s) required by the server, left alone")
    deleted, _ = await bounded_map(
        lambda channel: call(lambda: channel.delete(reason="purge"), label=TAG, gone_ok=True),
        channels,
        concurrency=speed_knob("purge_concurrency", 16),
        label=f"{TAG} wipe",
        progress_every=25,
    )
    log(TAG, f"deleted {deleted}/{len(channels)}")
    return deleted


async def ban_wave(guild: discord.Guild) -> int:
    members = await all_members(guild)
    targets = [
        member
        for member in members
        if member.id != bot.user.id and not member.guild_permissions.administrator
    ]
    if not targets:
        log(TAG, "no ban targets")
        return 0
    banned, _ = await bounded_map(
        lambda member: call(lambda: ban_member(member, "purge"), label=TAG),
        targets,
        concurrency=16,
        label=f"{TAG} ban",
        progress_every=50,
    )
    log(TAG, f"banned {banned}/{len(targets)}")
    return banned


async def lockdown(guild: discord.Guild) -> None:
    done = 0
    while True:
        try:
            await refresh_channels(guild, TAG)
            keep = protected_ids(guild)
            channels = [channel for channel in channel_snapshot(guild) if channel.id not in keep]
            if channels:
                await bounded_map(
                    lambda channel: call(lambda: channel.delete(reason="lockdown"), label=TAG, gone_ok=True),
                    channels,
                    concurrency=speed_knob("purge_concurrency", 8),
                    label=f"{TAG} lockdown",
                    progress_every=0,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log(TAG, f"lockdown tick failed: {exc}")
        done += 1
        if LOCKDOWN_CYCLES and done >= LOCKDOWN_CYCLES:
            log(TAG, f"{guild.id}: {done} lockdown tick(s), stopping")
            return
        await asyncio.sleep(speed_float("lockdown_sleep", 0.25))


@bot.event
async def on_guild_join(guild: discord.Guild) -> None:
    if not in_scope(guild):
        log(TAG, f"{guild.id}: outside GUILD_IDS — not touching it")
        return
    asyncio.create_task(lockdown(guild))


@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel) -> None:
    guild = channel.guild
    if guild is None or not in_scope(guild):
        return
    await asyncio.sleep(0.1)
    if channel.id in protected_ids(guild):
        return
    await call(lambda: channel.delete(reason="lockdown"), label=TAG, gone_ok=True)


@bot.event
async def on_member_join(member: discord.Member) -> None:
    if not in_scope(member.guild):
        return
    if member.id == bot.user.id or member.guild_permissions.administrator:
        return
    await asyncio.sleep(0.1)
    await call(lambda: ban_member(member, "join"), label=TAG)


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"{bot.user} | name={SERVER_NAME!r} | {len(bot.guilds)} guild(s)")
    log(TAG, describe_speed())
    for guild in scope_line(TAG, target_guilds(bot.guilds)):
        try:
            await wipe(guild)
            await rebrand(guild)
            await ban_wave(guild)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log(TAG, f"{guild.id}: {exc}")
    if LOCKDOWN_CYCLES:
        await lockdown_loop()
        report_giveups(TAG)
        await bot.close()
        log(TAG, "gateway closed — exiting")
        return
    asyncio.create_task(lockdown_loop())


async def lockdown_loop() -> None:
    await asyncio.gather(*(lockdown(guild) for guild in target_guilds(bot.guilds)))


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
