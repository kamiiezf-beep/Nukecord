import asyncio
import datetime
import discord

from settings import TOKEN

intents = discord.Intents.default()
intents.guilds = True
bot = discord.Client(intents=intents)


async def clean_exit(guild):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        print(f"[{ts}] Leaving ({guild.id})")
        await guild.leave()
        return True
    except Exception as e:
        print(f"[{ts}] Failed: {e}")
        return False


@bot.event
async def on_ready():
    print(f"[CLEAN] {bot.user} — leaving {len(bot.guilds)} server(s)")
    for guild in list(bot.guilds):
        await clean_exit(guild)
        await asyncio.sleep(0.5)
    await bot.close()


if __name__ == "__main__":
    bot.run(TOKEN)
