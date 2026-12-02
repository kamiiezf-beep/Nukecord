"""
dm.py — mass DM with embed rotation.

DMs share one of Discord's tightest per-route buckets, so every send goes
through the shared governor with a bounded pool. A 429 is retried with the
server's own retry_after, never by recursively re-awaiting the same call.
"""

from __future__ import annotations

import asyncio

import discord

from core import FAILED, RATELIMIT_WAIT, all_members, bind_client, bounded_map, call, in_scope, log, pick, render, report_giveups, scope_line, target_guilds
from settings import TOKEN, get_dm_messages, get_speed_preset

TAG = "[DM]"
POOL = get_dm_messages()
speeds = get_speed_preset()

intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


def build_embed(text: str) -> discord.Embed:
    embed = discord.Embed(description=text, colour=0xFF0000)
    if bot.user and bot.user.avatar:
        embed.set_thumbnail(url=bot.user.avatar.url)
    return embed


async def send_one(member: discord.Member, index: int = 0) -> bool:
    embed = build_embed(render(pick(POOL), index))
    return (await call(lambda: member.send(embed=embed), label=TAG)) is not FAILED


async def blast(guild: discord.Guild) -> int:
    members = [m for m in await all_members(guild) if not m.bot and m.id != bot.user.id]
    if not members or not POOL:
        return 0
    log(TAG, f"{guild.id}: {len(members)} targets | {len(POOL)} templates")
    # {i} is the member's slot, so a template pool reads as a sequence rather
    # than the same line with the same number sent to everyone.
    order = {member.id: position for position, member in enumerate(members)}
    sent, failed = await bounded_map(
        lambda member: send_one(member, order.get(member.id, 0)),
        members,
        concurrency=max(2, speeds["chunk_size"] // 2),
        label=f"{TAG} send",
        progress_every=100,
    )
    log(TAG, f"{guild.id}: {sent} sent, {failed} failed")
    return sent


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"{bot.user} ready — {len(bot.guilds)} guild(s)")
    if not POOL:
        log(TAG, "no dm_messages configured — skipping")
        await bot.close()
        log(TAG, "gateway closed — exiting")
        return
    total = 0
    for guild in scope_line(TAG, target_guilds(bot.guilds)):
        try:
            total += await blast(guild)
            await asyncio.sleep(speeds.get("guild_spacing", 0.5))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log(TAG, f"{guild.id}: {exc}")
    report_giveups(TAG)
    log(TAG, f"done — {total} DMs")
    await bot.close()
    log(TAG, "gateway closed — exiting")


@bot.event
async def on_member_join(member: discord.Member) -> None:
    if not member.bot and POOL and in_scope(member.guild):
        asyncio.create_task(send_one(member))


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
