"""
clean.py — burn the footprint and leave.

A bot that owns the guild deletes it outright; otherwise it leaves. Every
guild is processed through the shared governor so the leave/delete bucket
does not 429 halfway through a ten-guild account.
"""

from __future__ import annotations

import discord

from core import FAILED, RATELIMIT_WAIT, bind_client, bounded_map, call, log, report_giveups, scope_line, target_guilds
from settings import TOKEN

TAG = "[CLEAN]"
intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


async def clean_exit(guild: discord.Guild) -> bool:
    me = guild.me
    if me is not None and guild.owner_id == bot.user.id:
        result = await call(lambda: guild.delete(), label=TAG, gone_ok=True)
        if result is not FAILED:
            log(TAG, f"deleted {guild.id}")
            return True
        log(TAG, f"delete failed on {guild.id}, leaving")
    result = await call(lambda: guild.leave(), label=TAG)
    if result is not FAILED:
        log(TAG, f"left {guild.id}")
        return True
    log(TAG, f"leave failed on {guild.id}")
    return False


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"{bot.user} — {len(bot.guilds)} guild(s)")
    await bounded_map(
        clean_exit,
        scope_line(TAG, target_guilds(bot.guilds)),
        concurrency=3,
        label=f"{TAG} exit",
        progress_every=0,
    )
    report_giveups(TAG)
    await bot.close()


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
