"""
silent.py — mass ban without channel noise.

Chunked ban waves through a bounded pool: a 50k-member guild never
materialises 50k live ban coroutines, and every ban goes through the
shared governor so the ban bucket drains at Discord's pace instead of
tripping 429s.
"""

from __future__ import annotations

import asyncio

import discord

from core import RATELIMIT_WAIT, all_members, bind_client, bounded_map, call, in_scope, log, report_giveups, scope_line, target_guilds
from settings import TOKEN, ban_member, get_speed_preset

TAG = "[SILENT]"
speeds = get_speed_preset()
intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


async def ban_wave(guild: discord.Guild) -> int:
    me = guild.me
    if me is None or not me.guild_permissions.ban_members:
        log(TAG, f"{guild.id}: no ban permission")
        return 0

    members = await all_members(guild)
    targets = [
        member
        for member in members
        if member.id != bot.user.id
        and not member.guild_permissions.administrator
        and not member.guild_permissions.manage_guild
    ]
    if not targets:
        # "no targets" alone cannot be told apart from a broken member read.
        # Name what was walked and why each one was skipped.
        bots = sum(1 for m in members if m.bot)
        protected = sum(
            1 for m in members
            if not m.bot and m.id != bot.user.id
            and (m.guild_permissions.administrator or m.guild_permissions.manage_guild)
        )
        log(TAG, f"{guild.id}: no targets — walked {len(members)} member(s): "
                 f"{bots} bot(s), {protected} admin/manage_guild, 0 open")
        return 0

    log(TAG, f"{guild.id}: banning {len(targets)}")
    banned, failed = await bounded_map(
        lambda member: call(lambda: ban_member(member), label=TAG),
        targets,
        concurrency=max(2, speeds["chunk_size"] // 2),
        label=f"{TAG} ban",
        progress_every=100,
    )
    log(TAG, f"{guild.id}: {banned} banned, {failed} failed")
    return banned


@bot.event
async def on_member_join(member: discord.Member) -> None:
    if not in_scope(member.guild):
        return
    if member.id == bot.user.id or member.guild_permissions.administrator:
        return
    await asyncio.sleep(0.05)
    await call(lambda: ban_member(member), label=TAG)


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"{bot.user} ready — {len(bot.guilds)} guild(s)")
    for guild in scope_line(TAG, target_guilds(bot.guilds)):
        try:
            await ban_wave(guild)
            await asyncio.sleep(speeds.get("guild_spacing", 0.5))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log(TAG, f"{guild.id}: {exc}")
    report_giveups(TAG)
    await bot.close()
    log(TAG, "gateway closed — exiting")


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
