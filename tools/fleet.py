"""
fleet.py — run one pipeline across many tokens at once.

Discord's write ceiling is per-token. A single user token measured out at
roughly one write per 2.4 s once its window closed; a bot token gets 50 req/s
global with 5-per-5s per channel. The only honest way to go faster is more
tokens sharing the same work, so this module runs one FIFO work queue drained
by N independent clients, each with its own governor and its own rate budget.

Tokens are discovered in this order:
    1. profile.BOT_TOKEN / profile.token
    2. NukeBotConfig/config.json  ->  bots[].token
    3. NukeBotConfig/harvest.json ->  valid[].token   (single-token fallback)

    python tools/fleet.py status
    python tools/fleet.py run --phase flood --count 200 --burst 10
    python tools/fleet.py run --phase purge
    python tools/fleet.py run --phase create --count 60
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rest import Client, RestError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _conf_dir() -> Path:
    """Where config.json and harvest.json live.

    A packaged build ships its code read-only, so the shell relocates the config
    to APPDATA and names it in NUKECORD_CONF. This used to be `ROOT /
    "NukeBotConfig"` unconditionally, so the copy inside an install looked at
    `resources/NukeBotConfig` and reported an empty fleet while the panel beside
    it showed four bots. Same rule as `deploy._conf_dir()`.
    """
    override = os.environ.get("NUKECORD_CONF") or os.environ.get("NUKECORD_DATA")
    if override:
        return Path(override)
    cfg = os.environ.get("CONFIG_PATH")
    if cfg:
        return Path(cfg).resolve().parent
    return ROOT / "NukeBotConfig"


CONF = _conf_dir()
REASON = "fleet"


# --------------------------------------------------------------------------
# token discovery
# --------------------------------------------------------------------------
def _text(value: object) -> str:
    """Any JSON value as a stripped string.

    Both files below are hand-editable: a token that arrives as a number or a
    name that arrives as a list used to raise AttributeError from `.strip()` on
    the one path that decides what the fleet even is. Same rule as
    `deploy._text` — a junk value becomes a value the caller can refuse by name.
    """
    return str(value if value is not None else "").strip()


def _object(path: Path) -> dict:
    """The JSON object in a file, or {}. Never raises: a half-edited file is {}."""
    try:
        # utf-8-sig, like deploy.read_config: an editor that writes a BOM must
        # not read as an empty fleet.
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _dicts(value: object) -> list[dict]:
    """The dict rows of a JSON array, skipping anything else."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


@dataclass
class TokenRef:
    token: str
    name: str
    source: str
    client: Client | None = None
    me: dict = field(default_factory=dict)


def discover() -> list[TokenRef]:
    found: list[TokenRef] = []
    seen: set[str] = set()

    def add(token: object, name: object, source: str) -> None:
        token = _text(token)
        if not token or token in seen:
            return
        seen.add(token)
        found.append(TokenRef(token=token, name=_text(name) or source, source=source))

    cfg = _object(CONF / "config.json")
    root_token = _text(cfg.get("token"))
    if root_token:
        add(root_token, "root", "config.token")
    for index, bot in enumerate(_dicts(cfg.get("bots"))):
        add(bot.get("token"), bot.get("name") or f"bot{index}", "config.bots")

    harvest = _object(CONF / "harvest.json")
    for index, entry in enumerate(_dicts(harvest.get("valid"))):
        meta = entry.get("validation")
        meta = meta if isinstance(meta, dict) else {}
        add(entry.get("token"), meta.get("username") or f"harvest{index}", "harvest")

    return found


# --------------------------------------------------------------------------
# work queue
# --------------------------------------------------------------------------
@dataclass
class Metrics:
    name: str
    done: int = 0
    failed: int = 0
    started: float = field(default_factory=time.perf_counter)

    def rate(self) -> float:
        return self.done / max(time.perf_counter() - self.started, 1e-6)


async def drain(
    queue: asyncio.Queue,
    ref: TokenRef,
    worker: Callable[[Client, Any], Awaitable[None]],
    metrics: Metrics,
) -> None:
    client = ref.client
    assert client is not None
    while True:
        item = await queue.get()
        if item is None:
            queue.task_done()
            return
        try:
            await worker(client, item)
            metrics.done += 1
        except (RestError, asyncio.TimeoutError, OSError):
            metrics.failed += 1
        except Exception:
            metrics.failed += 1
        finally:
            queue.task_done()


async def run_fleet(
    refs: list[TokenRef],
    items: list[Any],
    worker: Callable[[Client, Any], Awaitable[None]],
    *,
    rps: float,
    concurrency: int,
) -> dict[str, Any]:
    queue: asyncio.Queue = asyncio.Queue()
    for item in items:
        queue.put_nowait(item)
    for _ in refs:
        queue.put_nowait(None)

    # One row per client, kept in the same order as `refs`. Keyed by name, two
    # bots that share a display name shared one row and the per-token table then
    # read client stats off the wrong index.
    metrics = [Metrics(ref.name) for ref in refs]
    started = time.perf_counter()

    await asyncio.gather(
        *(drain(queue, ref, worker, row) for ref, row in zip(refs, metrics)),
        return_exceptions=True,
    )
    elapsed = max(time.perf_counter() - started, 1e-6)

    done = sum(row.done for row in metrics)
    failed = sum(row.failed for row in metrics)
    per_token: dict[str, dict[str, Any]] = {}
    for index, (ref, row) in enumerate(zip(refs, metrics)):
        label = ref.name
        if label in per_token:
            label = f"{ref.name} #{index + 1}"
        client = ref.client
        per_token[label] = {
            "done": row.done,
            "failed": row.failed,
            "rps": round(row.rate(), 2),
            "requests": client.stats.requests if client else 0,
            "429": client.stats.ratelimited if client else 0,
        }
    return {
        "tokens": len(refs),
        "items": len(items),
        "done": done,
        "failed": failed,
        "elapsed_s": round(elapsed, 2),
        "aggregate_rps": round(done / elapsed, 2),
        "per_token": per_token,
    }


# --------------------------------------------------------------------------
# workers
# --------------------------------------------------------------------------
async def w_message(client: Client, item: dict) -> None:
    await client.request(
        "POST",
        f"/channels/{item['channel']}/messages",
        json_body={"content": item["content"]},
        reason=REASON,
    )


async def w_channel(client: Client, item: dict) -> None:
    await client.request(
        "POST",
        f"/guilds/{item['guild']}/channels",
        json_body={"name": item["name"], "type": 0},
        reason=REASON,
    )


async def w_delete_channel(client: Client, item: dict) -> None:
    try:
        await client.request("DELETE", f"/channels/{item['channel']}", reason=REASON)
    except RestError as exc:
        if exc.status not in (403, 404):
            raise


async def w_webhook(client: Client, item: dict) -> None:
    hook = await client.request(
        "POST",
        f"/channels/{item['channel']}/webhooks",
        json_body={"name": item["name"]},
        reason=REASON,
    )
    _status, hook = hook
    hook_id = hook["id"]
    for index in range(item["burst"]):
        await client.request(
            "POST",
            f"/webhooks/{hook_id}/{hook['token']}",
            json_body={"content": item["content"], "username": item["name"]},
            auth=False,
        )
    await client.request("DELETE", f"/webhooks/{hook_id}", reason=REASON)


async def w_thread(client: Client, item: dict) -> None:
    _status, thread = await client.request(
        "POST",
        f"/channels/{item['channel']}/threads",
        json_body={
            "name": item["name"],
            "type": 11,
            "auto_archive_duration": 60,
        },
        reason=REASON,
    )
    await client.request(
        "POST",
        f"/channels/{thread['id']}/messages",
        json_body={"content": item["content"]},
    )


async def w_ban(client: Client, item: dict) -> None:
    await client.request(
        "PUT",
        f"/guilds/{item['guild']}/bans/{item['user']}",
        reason=REASON,
    )


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
async def cmd_status(refs: list[TokenRef]) -> int:
    if not refs:
        print("no tokens configured — add them to NukeBotConfig/config.json")
        return 1
    print(f"{len(refs)} token(s)\n")
    header = f"{'name':<22} {'kind':<5} {'source':<13} {'guilds':>7}  id"
    print(header)
    print("-" * len(header))
    async with asyncio.TaskGroup() as group:
        async def probe(ref: TokenRef) -> None:
            try:
                async with Client(ref.token, label=ref.name, rps=3) as client:
                    me = await client.identify()
                    ref.me = me
                    guilds = await client.guilds()
                    kind = "BOT" if me.get("_is_bot") else "USER"
                    print(
                        f"{ref.name[:22]:<22} {kind:<5} {ref.source:<13} {len(guilds):>7}  {me.get('id')}"
                    )
            except Exception as exc:
                print(f"{ref.name[:22]:<22} {'?':<5} {ref.source:<13} {'-':>7}  {exc.__class__.__name__}")
        for ref in refs:
            group.create_task(probe(ref))
    return 0


def sandbox_guild() -> str:
    """The guild `sandbox_lock.json` names, or "" when there is no readable one."""
    return _text(_object(CONF / "sandbox_lock.json").get("guild_id"))


async def cmd_run(refs: list[TokenRef], args: argparse.Namespace) -> int:
    if not refs:
        print("no tokens configured — add them to NukeBotConfig/config.json")
        return 1

    # The lock was read unconditionally, so `fleet run --guild 123` in a checkout
    # with no sandbox_lock.json died on FileNotFoundError before it looked at the
    # --guild that made the file unnecessary.
    gid = _text(args.guild)
    if not gid:
        gid = sandbox_guild()
        if not gid:
            print(f"no --guild, and {CONF / 'sandbox_lock.json'} has no guild_id")
            return 2

    clients = [
        Client(ref.token, label=ref.name, rps=args.rps, concurrency=args.concurrency)
        for ref in refs
    ]
    for ref, client in zip(refs, clients):
        ref.client = client

    async with asyncio.TaskGroup() as group:
        for client in clients:
            group.create_task(client.__aenter__())

    try:
        for ref in refs:
            assert ref.client is not None
            try:
                ref.me = await ref.client.identify()
            except Exception as exc:  # noqa: BLE001 - one dead token is a sentence
                # A dead token used to raise out of cmd_run as a traceback from
                # inside the fleet runner, which is the first thing a buyer sees.
                print(f"{ref.name}: {type(exc).__name__}: {exc}"[:200])
                print("fleet: fix or remove that token, nothing was sent")
                return 2

        bots = sum(1 for ref in refs if ref.me.get("_is_bot"))
        print(
            f"fleet: {len(refs)} token(s) — {bots} bot / {len(refs) - bots} user "
            f"@ {args.rps} rps each, concurrency {args.concurrency}"
        )

        channels = await refs[0].client.try_request("GET", f"/guilds/{gid}/channels") or []
        # A reply that is not a list of channel objects is no channels, not a
        # crash halfway through the phase that is about to delete them.
        channels = [row for row in channels if isinstance(row, dict) and row.get("id")]
        text_channels = [str(row["id"]) for row in channels if row.get("type") == 0]
        print(f"guild {gid}: {len(channels)} channel(s), {len(text_channels)} text\n")

        if args.phase == "purge":
            items = [{"channel": c["id"]} for c in channels]
            result = await run_fleet(refs, items, w_delete_channel, rps=args.rps, concurrency=args.concurrency)

        elif args.phase == "create":
            items = [
                {"guild": gid, "name": f"{args.name}-{i:03d}"}
                for i in range(args.count)
            ]
            result = await run_fleet(refs, items, w_channel, rps=args.rps, concurrency=args.concurrency)

        elif args.phase == "flood":
            if not text_channels:
                print("no text channels to flood")
                return 2
            items = []
            for burst in range(args.burst):
                for cid in text_channels:
                    items.append(
                        {
                            "channel": cid,
                            "content": f"@everyone {args.content} {burst}",
                        }
                    )
            result = await run_fleet(refs, items, w_message, rps=args.rps, concurrency=args.concurrency)

        elif args.phase == "webhooks":
            targets = text_channels[: args.count]
            items = [
                {
                    "channel": cid,
                    "name": f"hook-{random.randint(1000, 9999)}",
                    "burst": args.burst,
                    "content": f"@everyone {args.content}",
                }
                for cid in targets
            ]
            result = await run_fleet(refs, items, w_webhook, rps=args.rps, concurrency=args.concurrency)

        elif args.phase == "threads":
            targets = text_channels[: args.count]
            items = [
                {"channel": cid, "name": f"thread-{i}", "content": args.content}
                for i, cid in enumerate(targets)
            ]
            result = await run_fleet(refs, items, w_thread, rps=args.rps, concurrency=args.concurrency)

        else:
            print(f"unknown phase {args.phase!r}")
            return 2

    finally:
        for client in clients:
            if client._session:
                await client.__aexit__(None, None, None)

    print(json.dumps(result, indent=2))
    out = CONF / f"fleet_{args.phase}_{int(time.time())}.json"
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"\nreport {out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Nukecord fleet runner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="probe every configured token")

    run = sub.add_parser("run", help="drain a work queue with every token")
    run.add_argument("--phase", default="flood",
                     choices=("purge", "create", "flood", "webhooks", "threads"))
    run.add_argument("--guild", default=None)
    run.add_argument("--count", type=int, default=60, help="channels / targets")
    run.add_argument("--burst", type=int, default=5, help="messages or hooks per target")
    run.add_argument("--name", default="nuked")
    run.add_argument("--content", default="nuked")
    run.add_argument("--rps", type=float, default=8.0, help="rate per token")
    run.add_argument("--concurrency", type=int, default=6, help="in-flight per token")

    args = ap.parse_args()
    refs = discover()

    if args.cmd == "status":
        return asyncio.run(cmd_status(refs))
    return asyncio.run(cmd_run(refs, args))


if __name__ == "__main__":
    raise SystemExit(main())
