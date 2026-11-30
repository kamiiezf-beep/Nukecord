"""
chaos.py — god-role injection.

Creates an all-permissions role, lifts it above the bot's own role, and
grants it to every human member through a bounded pool. Uses the shared
governor instead of a hand-rolled rate guard, and the token resolver from
settings so multi-bot launches hand each process its own token.
"""

from __future__ import annotations

import asyncio

import discord

from core import FAILED, RATELIMIT_WAIT, all_members, bind_client, bounded_map, call, log, report_giveups, scope_line, target_guilds
from settings import TOKEN, describe_speed, speed_knob

TAG = "[CHAOS]"
ROLE_NAME = "Member"
intents = discord.Intents.all()
bot = discord.Client(intents=intents, max_ratelimit_timeout=RATELIMIT_WAIT)


async def inject(guild: discord.Guild) -> int:
    me = guild.me
    if me is None or not me.guild_permissions.manage_roles:
        log(TAG, f"{guild.id}: no manage_roles permission")
        return 0

    # A second run used to create a second all-permissions role with the same
    # name, and a fifth run five of them. Reuse the one already fitted.
    role = next(
        (r for r in guild.roles if r.name == ROLE_NAME and not r.managed
         and r.permissions.administrator),
        None,
    )
    if role is not None:
        log(TAG, f"{guild.id}: reusing '{ROLE_NAME}' at position {role.position}")
    else:
        created = await call(
            lambda: guild.create_role(
                name=ROLE_NAME,
                permissions=discord.Permissions.all(),
                colour=discord.Colour.default(),
                hoist=False,
                mentionable=False,
                reason="Member update",
            ),
            label=TAG,
        )
        if created is FAILED:
            log(TAG, f"{guild.id}: role create failed")
            return 0
        role = created

    # A bot can only place a role strictly below its own top role, so the
    # ceiling is `top - 1`, and position 0 does not exist: a bot whose top role
    # sits at 1 has nowhere to put it. Clamp instead of asking Discord for an
    # impossible move, which it answers with "Cannot move role to position 0 or
    # below" and leaves the role at the bottom of the list.
    ceiling = me.top_role.position - 1
    if ceiling >= 1 and role.position != ceiling:
        moved = await call(lambda: role.edit(position=ceiling), label=TAG)
        if moved is FAILED:
            log(TAG, f"{guild.id}: role left at position {role.position} (ceiling {ceiling})")
    elif ceiling < 1:
        log(TAG, f"{guild.id}: top role is at {me.top_role.position}, role cannot be lifted")

    members = [member for member in await all_members(guild)
               if not member.bot and member.id != bot.user.id]
    if not members:
        log(TAG, f"{guild.id}: no human members — nothing to grant")
        return 0

    async def grant(member: discord.Member) -> bool:
        return (await call(lambda: member.add_roles(role, reason="Role sync"), label=TAG)) is not FAILED

    granted, failed = await bounded_map(
        grant, members, concurrency=speed_knob("chaos_concurrency", 16), label=f"{TAG} grant", progress_every=0
    )
    log(TAG, f"{guild.id}: {granted} granted, {failed} failed")
    return granted


@bot.event
async def on_ready() -> None:
    bind_client(bot)
    log(TAG, f"{bot.user} ready — {len(bot.guilds)} guild(s)")
    log(TAG, describe_speed())
    for guild in scope_line(TAG, target_guilds(bot.guilds)):
        try:
            await inject(guild)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log(TAG, f"{guild.id}: {exc}")
    report_giveups(TAG)
    log(TAG, "complete")
    await bot.close()
    log(TAG, "gateway closed — exiting")


if __name__ == "__main__":
    if not TOKEN:
        log(TAG, "no token configured")
        raise SystemExit(1)
    bot.run(TOKEN)
