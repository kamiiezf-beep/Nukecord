"""
webhook.py — webhook create/spam/delete flood.

The original implementation passed a coroutine object into the retry
wrapper and awaited it twice on a 429, which raises RuntimeError. This
version passes a callable so every retry builds a fresh coroutine, and
runs channels through a bounded pool.
"""

from __future__ import annotations

import asyncio

import discord

from core import FAILED, RATELIMIT_WAIT, bind_client, bounded_map, call, in_scope, log, pick, render, report_giveups, scope_line, target_guilds
from settings import (
    TOKEN,
    format_webhook_name,
    get_webhook_avatar,
    describe_speed,
    get_webhook_burst,
    get_webhook_messages,
    get_webhook_name,
    speed_knob,
)

TAG = "[WEBHOOK]"
POOL = get_webhook_messages()
AVATAR = get_webhook_avatar()
BURST = get_webhook_burst(30)
MENTIONS = discord.AllowedMentions(everyone=True, roles=True, users=True)

intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


async def flood_channel(channel: discord.TextChannel) -> int:
    # One identity per webhook. format_webhook_name() expands a random slot, so
    # calling it per message gave every line a different username — a channel of
    # 30 messages from 30 "different" accounts instead of one flooding hook.
    name = format_webhook_name()[:80]
    hook = await call(lambda: channel.create_webhook(name=name), label=TAG)
    if hook is FAILED:
        return 0

    # A webhook with its own avatar and a pooled image is the whole look; the
    # same attach_every knob as the flood phases decides how often one rides.
    import media as media_engine

    every = media_engine.attach_every()
    if every:
        await media_engine.load_pool()

    sent = 0
    for index in range(BURST):
        wants_file = every > 0 and media_engine.available() > 0 and index % every == 0

        def send_one(slot: int = index, with_file: bool = wants_file):
            more: dict = {"avatar_url": AVATAR} if AVATAR else {}
            # Built per attempt: a 429 retry must not resend a spent File.
            if with_file:
                more["file"] = media_engine.next_file()
            return hook.send(
                content=render(pick(POOL), slot),
                username=name,
                allowed_mentions=MENTIONS,
                **more,
            )

        result = await call(send_one, label=TAG)
        if result is not FAILED:
            sent += 1
    await call(lambda: hook.delete(), label=TAG, gone_ok=True)
    return sent


async def flood_guild(guild: discord.Guild) -> int:
    me = guild.me
    if me is None or not me.guild_permissions.manage_webhooks:
        log(TAG, f"{guild.id}: no manage_webhooks permission")
        return 0
    channels = [
        channel
        for channel in guild.channels
        if isinstance(channel, discord.TextChannel)
        and channel.permissions_for(me).send_messages
    ]
    if not channels or not POOL:
        return 0
    log(TAG, f"{guild.id}: {len(channels)} channels")
    # bounded_map counts channels, not messages: one channel that sent all 30
    # reads as 1. Sum the sends itself so the closing line is the message count.
    sent_total = 0

    async def run(channel: discord.TextChannel) -> bool:
        nonlocal sent_total
        count = await flood_channel(channel)
        sent_total += count
        return count > 0

    await bounded_map(
        run,
        channels,
        concurrency=speed_knob("webhook_concurrency", 32),
        label=f"{TAG} flood",
        progress_every=10,
    )
    return sent_total


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"{bot.user} ready | templates={len(POOL)}")
    log(TAG, describe_speed())
    log(TAG, f"avatar {'set' if AVATAR else 'off'} | names from {get_webhook_name()!r}")
    if not POOL:
        log(TAG, "no webhook_messages configured — skipping")
        await bot.close()
        log(TAG, "gateway closed — exiting")
        return
    total = 0
    for guild in scope_line(TAG, target_guilds(bot.guilds)):
        try:
            total += await flood_guild(guild)
            await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log(TAG, f"{guild.id}: {exc}")
    report_giveups(TAG)
    log(TAG, f"done — {total} webhook messages")
    await bot.close()
    log(TAG, "gateway closed — exiting")


@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel) -> None:
    if not (isinstance(channel, discord.TextChannel) and POOL):
        return
    if channel.guild is None or not in_scope(channel.guild):
        return
    asyncio.create_task(flood_channel(channel))


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
