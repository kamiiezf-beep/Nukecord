import asyncio
import discord
import random

from settings import TOKEN, get_dm_messages, get_speed_preset

DM_TEXTS = get_dm_messages()   # Strictly from config only
speeds = get_speed_preset()

DM_SEMAPHORE = asyncio.Semaphore(speeds["semaphore"])
BATCH_DELAY = speeds["batch_delay"]
GUILD_SPACING = speeds["guild_spacing"]

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.messages = True
intents.message_content = True

bot = discord.Client(intents=intents)


async def ultra_fast_dm(member, bot_user):
    if not DM_TEXTS:
        return False

    async with DM_SEMAPHORE:
        try:
            msg = random.choice(DM_TEXTS)
            embed = discord.Embed(description=msg, color=0xFF0000)
            if bot_user.avatar:
                embed.set_thumbnail(url=bot_user.avatar.url)
            await member.send(embed=embed)
            return True
        except discord.HTTPException as e:
            if e.status == 429:
                await asyncio.sleep(e.retry_after + 0.1)
                return await ultra_fast_dm(member, bot_user)
            return False
        except Exception:
            return False


async def mass_dm_blast(guild):
    members = [m for m in guild.members if not m.bot and m != bot.user]
    if not members or not DM_TEXTS:
        return 0

    print(f"[DM] {len(members)} members | {len(DM_TEXTS)} messages configured")
    total = 0
    batch_size = 25

    for i in range(0, len(members), batch_size):
        batch = members[i : i + batch_size]
        results = await asyncio.gather(
            *(ultra_fast_dm(m, bot.user) for m in batch),
            return_exceptions=True,
        )
        total += sum(1 for r in results if r is True)
        if i + batch_size < len(members):
            await asyncio.sleep(BATCH_DELAY)
    return total


@bot.event
async def on_ready():
    print(f"[DM] {bot.user} | dm_messages from GUI")
    if not DM_TEXTS:
        print("[DM] No DM messages configured - skipping")
        return

    total = 0
    for guild in bot.guilds:
        total += await mass_dm_blast(guild)
        await asyncio.sleep(GUILD_SPACING)
    print(f"[DM DONE] {total} DMs sent")


@bot.event
async def on_member_join(member):
    if not member.bot and DM_TEXTS:
        asyncio.create_task(ultra_fast_dm(member, bot.user))


if __name__ == "__main__":
    bot.run(TOKEN)