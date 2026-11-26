"""
ratebench.py — measure what the fleet actually delivers, not what it should.

The governor in `functions/core.py` is the only brake on the send path, so the
honest way to tune it is to point it at a throwaway guild and count deliveries
per wall-clock second. This tool builds its own channels, floods them through
the same `call()` wrapper omega uses, and prints throughput plus the ping count
Discord itself will show.

    python tools/ratebench.py --rps 45 --concurrency 64 --channels 64
    python tools/ratebench.py --fleet --messages 10 --channels 64

`--fleet` starts every bot in the config at once against the same channels.
That is the real ceiling test: rate limits are per token, so five tokens hold
five separate five-per-five-seconds buckets on every channel, and the only
shared ceiling left is the per-process governor.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "functions"))

import deploy  # noqa: E402


def pick_bots(cfg: dict, key: str) -> list[dict]:
    bots = deploy.bot_roster(cfg)
    if not bots:
        raise SystemExit("no bots in config")
    if not key or key.lower() in ("all", "fleet"):
        return bots
    for bot in bots:
        if bot["key"] == key or bot["name"].lower() == key.lower():
            return [bot]
    raise SystemExit(f"no bot matching {key!r}: {[b['key'] for b in bots]}")


def span(counter: dict) -> float:
    return (counter["last"] - counter["first"]) or 0.0


async def run(args) -> int:
    # The governor reads NUKE_RPS at import time, so it is set before core loads.
    os.environ["NUKE_RPS"] = str(args.rps)
    import discord  # noqa: E402
    import core  # noqa: E402

    cfg = deploy.read_config(args.config)
    bots = pick_bots(cfg, args.bot)
    guild_id = int(args.guild) if args.guild else None
    mentions = discord.AllowedMentions(everyone=True, roles=True, users=True)

    clients = [discord.Client(intents=discord.Intents.all()) for _ in bots]
    stats = [{"tag": bots[i]["key"], "sent": 0, "fail": 0, "ping": 0,
              "first": 0.0, "last": 0.0} for i in range(len(bots))]
    channels: list = []
    report: dict = {}

    def stamp(index: int) -> None:
        now = time.perf_counter()
        if not stats[index]["first"]:
            stats[index]["first"] = now
        stats[index]["last"] = now

    def make_blast(index: int):
        async def blast(channel) -> None:
            for _ in range(args.messages):
                body = args.message.replace("{i}", str(index + 1))
                try:
                    result = await core.call(
                        lambda: channel.send(body, allowed_mentions=mentions),
                        label="[BENCH]",
                    )
                except Exception:
                    stats[index]["fail"] += 1
                    continue
                if result is core.FAILED:
                    stats[index]["fail"] += 1
                    continue
                stats[index]["sent"] += 1
                if "@everyone" in body or "@here" in body:
                    stats[index]["ping"] += 1
                    core.THROUGHPUT.record("ping")
                stamp(index)
        return blast

    async def work() -> None:
        guild = None
        for client in clients:
            if client.guilds:
                guild = client.get_guild(guild_id) if guild_id else client.guilds[0]
                if guild:
                    break
        if guild is None:
            report["error"] = "no shared guild"
            return

        print(f"guild   : {guild.name} ({guild.id})", flush=True)
        print(f"bots    : {', '.join(b['key'] for b in bots)}", flush=True)
        print(f"cap     : rps={args.rps} concurrency={args.concurrency} "
              f"channels={args.channels} msgs/ch={args.messages}", flush=True)

        creator = clients[0]
        print("setup   : creating channels…", flush=True)
        for index in range(args.channels):
            created = await core.call(
                lambda i=index: guild.create_text_channel(f"bench-{i:03d}"),
                label="[BENCH]",
            )
            if created is not core.FAILED:
                channels.append(created)
        print(f"setup   : {len(channels)} channels ready", flush=True)
        if not channels:
            report["error"] = "no channels created"
            return

        concurrency = min(args.concurrency, len(channels))
        started = time.perf_counter()
        await asyncio.gather(
            *(
                core.bounded_map(
                    make_blast(index), channels,
                    concurrency=concurrency,
                    label="[BENCH] flood", progress_every=0,
                )
                for index in range(len(clients))
            )
        )
        spent = time.perf_counter() - started

        total = sum(s["sent"] for s in stats)
        pings = sum(s["ping"] for s in stats)
        fails = sum(s["fail"] for s in stats)
        print("", flush=True)
        print(f"sent    : {total} messages ({fails} failed)", flush=True)
        print(f"wall    : {spent:.2f}s", flush=True)
        print(f"through : {total / spent:.1f} msg/s  ({total / spent * 60:.0f} msg/min)", flush=True)
        print(f"pings   : {pings} @everyone/@here", flush=True)
        for entry in stats:
            window = span(entry) or 1.0
            print(f"  {entry['tag']:<4} {entry['sent']:>5} msgs  "
                  f"{entry['sent'] / window:>6.1f}/s  {entry['fail']} fail", flush=True)
        print(f"governor: rps={core.GOVERNOR.rps:.1f} penalties={core.GOVERNOR.penalties}", flush=True)

        if not args.keep:
            print("cleanup : deleting channels…", flush=True)
            await core.bounded_map(
                lambda channel: core.call(lambda: channel.delete(), label="[BENCH]"),
                channels, concurrency=16, label="[BENCH] cleanup", progress_every=0,
            )
        report["total"] = total

    @clients[0].event
    async def on_ready() -> None:
        try:
            await work()
        except Exception as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            for client in clients:
                await client.close()

    tasks = [asyncio.create_task(client.start(bot["token"])) for client, bot in zip(clients, bots)]
    # The first client drives the bench inside on_ready; the rest only need to
    # be connected so their tokens hold their own channel buckets.
    await tasks[0]
    for task in tasks[1:]:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks[1:], return_exceptions=True)

    if report.get("error"):
        print(f"error: {report['error']}", flush=True)
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="measure fleet message throughput")
    ap.add_argument("--bot", default="", help="roster key or name; 'fleet' for all")
    ap.add_argument("--fleet", action="store_true", help="shortcut for --bot fleet")
    ap.add_argument("--guild", default="", help="guild id; default the first shared guild")
    ap.add_argument("--config", default=None)
    ap.add_argument("--rps", type=int, default=45)
    ap.add_argument("--concurrency", type=int, default=64)
    ap.add_argument("--channels", type=int, default=48)
    ap.add_argument("--messages", type=int, default=10)
    ap.add_argument("--keep", action="store_true", help="skip channel cleanup")
    ap.add_argument(
        "--message", default="@everyone @here bench ping {i}",
        help="payload per message; {i} expands to the bot index",
    )
    args = ap.parse_args()
    if args.fleet:
        args.bot = "fleet"
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
