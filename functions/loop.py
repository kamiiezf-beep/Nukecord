"""
loop.py — infinite rebuild loop.

Wipes, rebuilds and refills the guild forever. Each cycle is bounded so a
long-running loop does not accumulate leaked tasks, and the shared
governor absorbs the 429 pressure that an infinite loop inevitably meets.
"""

from __future__ import annotations

import asyncio
import os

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
    get_server_name,
    keep_branding,
    load_guild_icon,
    speed_float,
    speed_knob,
)

TAG = "[LOOP]"
SERVER_NAME = get_server_name()
CHANNEL_NAME = get_channel_name()
CHANNELS_PER_CYCLE = max(1, min(get_channel_count(), 50))
MESSAGES_PER_CHANNEL = get_messages_per_channel()
CYCLE_SLEEP = 2.0
MENTIONS = discord.AllowedMentions(everyone=True, roles=True, users=True)


def _cycles(key: str) -> int:
    """0 means forever; any other value is the pass count before a clean exit.

    The loop is meant to run until stopped, but a test pass needs a bound: a
    module that never closes reads as a failed run in any runner that grades
    the exit code.
    """
    try:
        return max(0, int(str(os.environ.get(key) or "0").strip() or 0))
    except ValueError:
        return 0


CYCLES = _cycles("LOOP_CYCLES")

# Guild ids with a loop task already running. See nuke_loop().
LOOPING: set[int] = set()

intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


async def one_cycle(guild: discord.Guild) -> None:
    if not keep_branding():
        icon = load_guild_icon("nuke_bot.png")
        kwargs: dict = {"name": SERVER_NAME}
        if icon:
            kwargs["icon"] = icon
        await call(lambda: guild.edit(**kwargs), label=TAG)

    await refresh_channels(guild, TAG)
    keep = undeletable_channel_ids(guild)
    channels = [channel for channel in channel_snapshot(guild) if channel.id not in keep]
    await bounded_map(
        lambda channel: call(lambda: channel.delete(reason="loop"), label=TAG, gone_ok=True),
        channels,
        concurrency=speed_knob("loop_concurrency", 16),
        label=f"{TAG} wipe",
        progress_every=0,
    )

    def make(index: int):
        name = render(f"{CHANNEL_NAME}-{{rand}}", index)[:100]
        return call(lambda: guild.create_text_channel(name, reason="loop"), label=TAG)

    created, _ = await bounded_map(
        make,
        range(CHANNELS_PER_CYCLE),
        concurrency=speed_knob("create_concurrency", 2),
        label=f"{TAG} create",
        progress_every=0,
    )

    message = get_channel_msg()
    if not message:
        log(TAG, "no channel message configured — cycle empty")
        return

    import media as media_engine

    every = media_engine.attach_every()
    if every:
        await media_engine.load_pool()

    fresh = [c for c in guild.channels if isinstance(c, discord.TextChannel)]
    files = 0
    sends = 0

    async def blast(channel: discord.TextChannel) -> None:
        nonlocal files, sends
        for slot in range(MESSAGES_PER_CHANNEL):
            body = render(message, slot)
            wants_file = every > 0 and media_engine.available() > 0 and slot % every == 0
            if wants_file:
                result = await call(
                    lambda: channel.send(body, file=media_engine.next_file(),
                                         allowed_mentions=MENTIONS),
                    label=TAG,
                )
            else:
                result = await call(
                    lambda: channel.send(body, allowed_mentions=MENTIONS), label=TAG
                )
            if result is not FAILED:
                sends += 1
                if wants_file:
                    files += 1

    fan = speed_knob("flood_concurrency", 64)
    log(TAG, f"flood: {len(fresh)} channel(s), {MESSAGES_PER_CHANNEL} msg each, "
             f"concurrency {min(fan, max(1, len(fresh)))} of {fan}")
    await bounded_map(blast, fresh, concurrency=min(fan, max(1, len(fresh))), label=f"{TAG} flood", progress_every=0)
    # Count the sends, not created x 10: a channel the server will not let us
    # delete stays in the flood, and the old line reported a number nobody saw.
    log(TAG, f"cycle done — {created} channels, {sends} messages"
             + (f", {files} file(s)" if every else ""))


async def nuke_loop(guild: discord.Guild) -> None:
    # One loop per guild. on_ready fires again on every reconnect, and a
    # re-subscribed gateway re-sends joins, so without this one server could
    # carry two independent wipes racing each other.
    if guild.id in LOOPING:
        log(TAG, f"{guild.id}: already looping — not starting a second pass")
        return
    LOOPING.add(guild.id)
    log(TAG, f"looping {guild.id}")
    try:
        done = 0
        while True:
            try:
                await one_cycle(guild)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log(TAG, f"{guild.id}: {exc}")
            done += 1
            if CYCLES and done >= CYCLES:
                log(TAG, f"{guild.id}: {done} cycle(s) done, stopping")
                return
            await asyncio.sleep(speed_float("cycle_sleep", CYCLE_SLEEP))
    finally:
        LOOPING.discard(guild.id)


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, describe_speed())
    log(TAG, f"{bot.user} ready — {len(bot.guilds)} guild(s)")
    tasks = [asyncio.create_task(nuke_loop(guild))
             for guild in scope_line(TAG, target_guilds(bot.guilds))]
    if CYCLES:
        await asyncio.gather(*tasks)
        report_giveups(TAG)
        await bot.close()
        log(TAG, "gateway closed — exiting")


@bot.event
async def on_guild_join(guild: discord.Guild) -> None:
    if not in_scope(guild):
        log(TAG, f"{guild.id}: outside GUILD_IDS — not touching it")
        return
    asyncio.create_task(nuke_loop(guild))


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
