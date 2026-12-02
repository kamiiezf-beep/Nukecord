"""
bench.py — measure the real request ceiling for a token.

The bench exists so the nuke pipeline is tuned from numbers instead of
folklore. It ramps a single channel's message endpoint across increasing
target rates, then reports achieved throughput, latency percentiles and the
429 count at each step. Whatever rate keeps 429s at zero is the one the
pipelines should default to.

    python tools/bench.py                       # ramp the harvested token
    python tools/bench.py --steps 2,6,12,24     # custom ramp
    python tools/bench.py --route channels      # write flood to N channels
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rest import Client, RestError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
from paths import conf_dir  # noqa: E402
CONF = conf_dir()


def token_from_harvest() -> str:
    data = json.loads((CONF / "harvest.json").read_text(encoding="utf-8"))
    valid = data.get("valid") or []
    if not valid:
        raise SystemExit("no harvested token")
    return valid[0]["token"]


def guild_from_lock() -> str:
    return json.loads((CONF / "sandbox_lock.json").read_text(encoding="utf-8"))["guild_id"]


async def make_scratch(c: Client, gid: str, count: int) -> list[str]:
    ids: list[str] = []
    for index in range(count):
        payload = await c.try_request(
            "POST",
            f"/guilds/{gid}/channels",
            json_body={"name": f"bench-{index}", "type": 0},
            reason="bench",
        )
        if payload:
            ids.append(payload["id"])
    return ids


async def bench_step(c: Client, channels: list[str], target_rps: float, requests: int) -> dict:
    """Fire `requests` sends across `channels`, paced by the client governor."""
    c.rps = target_rps
    c.base_rps = target_rps
    c._capacity = max(4.0, target_rps * 0.5)
    c._tokens = float(target_rps)
    c._penalty_until = 0.0
    c._last_refill = time.perf_counter()
    rl_before = c.stats.ratelimited

    latencies: list[float] = []
    rate_limited = 0
    errors = 0
    lock = asyncio.Lock()
    started = time.perf_counter()

    async def one(index: int) -> None:
        nonlocal rate_limited, errors
        cid = channels[index % len(channels)]
        t0 = time.perf_counter()
        try:
            await c.request(
                "POST",
                f"/channels/{cid}/messages",
                json_body={"content": f"bench {index}"},
            )
            async with lock:
                latencies.append((time.perf_counter() - t0) * 1000)
        except RestError as exc:
            async with lock:
                if exc.status == 429:
                    rate_limited += 1
                else:
                    errors += 1

    await asyncio.gather(*(one(i) for i in range(requests)), return_exceptions=True)
    elapsed = max(time.perf_counter() - started, 1e-6)

    def pct(values: list[float], p: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        idx = min(len(ordered) - 1, int(round((p / 100.0) * (len(ordered) - 1))))
        return round(ordered[idx], 1)

    return {
        "target_rps": target_rps,
        "requests": requests,
        "channels": len(channels),
        "ok": len(latencies),
        "429": rate_limited,
        "errors": errors,
        "elapsed_s": round(elapsed, 2),
        "achieved_rps": round(len(latencies) / elapsed, 2),
        "p50_ms": pct(latencies, 50),
        "p95_ms": pct(latencies, 95),
        "max_ms": round(max(latencies), 1) if latencies else 0,
        "discord_reported_429": c.stats.ratelimited - rl_before,
    }


async def amain() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", default="2,4,8,16,32", help="comma-separated target rps")
    ap.add_argument("--requests", type=int, default=60, help="requests per step")
    ap.add_argument("--channels", type=int, default=1, help="scratch channels to fan across")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    token = token_from_harvest()
    gid = guild_from_lock()

    async with Client(token, label="bench", rps=4, concurrency=args.concurrency) as c:
        me = await c.identify()
        c.me = me
        print(f"identity : {me.get('username')} bot={me.get('_is_bot')}")
        print(f"guild    : {gid}")
        print(f"channels : {args.channels}   requests/step: {args.requests}")
        print()

        channels = await make_scratch(c, gid, args.channels)
        if not channels:
            raise SystemExit("could not create a scratch channel")
        print(f"scratch  : {', '.join(channels)}\n")

        rows = []
        header = f"{'target':>7} {'achieved':>9} {'429':>5} {'err':>4} {'p50':>8} {'p95':>8} {'max':>8} {'secs':>6}"
        print(header)
        print("-" * len(header))

        for target in [float(x) for x in args.steps.split(",") if x.strip()]:
            row = await bench_step(c, channels, target, args.requests)
            rows.append(row)
            print(
                f"{row['target_rps']:>7.1f} {row['achieved_rps']:>9.2f} {row['429']:>5} "
                f"{row['errors']:>4} {row['p50_ms']:>7.1f}ms {row['p95_ms']:>7.1f}ms "
                f"{row['max_ms']:>7.1f}ms {row['elapsed_s']:>6.1f}"
            )
            await asyncio.sleep(3.0)  # let the penalty windows drain

        clean = [r for r in rows if r["429"] == 0 and r["errors"] == 0]
        ceiling = max((r["achieved_rps"] for r in clean), default=0.0)
        print()
        print(f"clean ceiling (0 x 429): {ceiling:.2f} req/s")
        if clean:
            best = max(clean, key=lambda r: r["achieved_rps"])
            print(f"  at target {best['target_rps']:.1f}  p95 {best['p95_ms']}ms")
            print(f"  recommended default --rps {max(2.0, round(best['achieved_rps'] * 0.85, 1))}")

        if not args.keep:
            for cid in channels:
                await c.try_request("DELETE", f"/channels/{cid}", reason="bench")
            print("scratch removed")

        out = CONF / f"bench_{int(time.time())}.json"
        out.write_text(json.dumps({"identity": me.get("username"), "rows": rows}, indent=2), encoding="utf-8")
        print(f"report {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
