import asyncio
import discord
import random

from settings import TOKEN, format_webhook_name, get_webhook_messages

SPAM_MSGS = get_webhook_messages()   # Will be strictly from config

intents = discord.Intents.default()
intents.guilds = True
intents.messages = True
intents.message_content = True

bot = discord.Client(intents=intents)


class WebhookFlooder:
    def __init__(self):
        self.semaphore = asyncio.Semaphore(8)
        self.guild_cooldowns = {}

    async def safe_webhook_request(self, coro):
        async with self.semaphore:
            try:
                return await coro
            except discord.HTTPException as e:
                if e.status == 429:
                    await asyncio.sleep(e.retry_after * 1.2)
                    return await coro
                raise

    async def create_and_spam_webhook(self, channel):
        if not SPAM_MSGS:
            return 0

        webhook = None
        sent_count = 0
        wh_name = format_webhook_name()

        try:
            webhook = await self.safe_webhook_request(
                channel.create_webhook(name=wh_name[:80])
            )

            spam_tasks = []
            for _ in range(30):
                msg = random.choice(SPAM_MSGS)
                spam_tasks.append(
                    self.safe_webhook_request(
                        webhook.send(content=msg, username=format_webhook_name()[:80])
                    )
                )

            results = await asyncio.gather(*spam_tasks, return_exceptions=True)
            sent_count = sum(1 for r in results if isinstance(r, discord.Message))

            await self.safe_webhook_request(webhook.delete())

        except Exception:
            if webhook:
                try:
                    await webhook.delete()
                except Exception:
                    pass
        return sent_count


async def flood_all_channels(guild, flooder):
    if not guild.me.guild_permissions.manage_webhooks:
        print(f"[WEBHOOK] Skipping - no manage_webhooks permission")
        return 0

    channels = [
        ch for ch in guild.channels
        if isinstance(ch, discord.TextChannel) and ch.permissions_for(guild.me).send_messages
    ]

    if not channels:
        return 0

    print(f"[WEBHOOK] Starting ({len(channels)} channels)")
    total = 0
    for ch in channels:
        total += await flooder.create_and_spam_webhook(ch)
    return total


@bot.event
async def on_ready():
    print(f"[WEBHOOK] {bot.user} | Messages loaded: {len(SPAM_MSGS)}")
    if not SPAM_MSGS:
        print("[WEBHOOK] No webhook messages set in GUI - nothing will be sent")
    flooder = WebhookFlooder()
    for guild in bot.guilds:
        await flood_all_channels(guild, flooder)
        await asyncio.sleep(1.8)
    print("[WEBHOOK] Finished")


@bot.event
async def on_guild_channel_create(channel):
    if isinstance(channel, discord.TextChannel) and SPAM_MSGS:
        flooder = WebhookFlooder()
        asyncio.create_task(flooder.create_and_spam_webhook(channel))


if __name__ == "__main__":
    bot.run(TOKEN)