"""tools/rest.py: the rate-limit window, and what a bad one used to do.

    python tools/selftest_rest.py

No network. A fake session stands in for aiohttp, so a 429 can be shaped
exactly as badly as a proxy would shape it: an HTML body with no JSON, an
infinite retry_after, a string global flag. Every one of those used to reach
`asyncio.sleep` or the rate governor raw.

The window is proven by the clock: a 429 sets `reset_at`, the next iteration of
the retry loop sleeps until it, so one 429 quoted at two seconds costs about two
seconds before the retry lands.
"""
from __future__ import annotations

import asyncio
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import rest as R  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")


class FakeResp:
    def __init__(self, status, text="", headers=None):
        self.status = status
        self._text = text
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._text


class FakeSession:
    """Hands out the queued responses in order, then an empty 200."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def request(self, *args, **kwargs):
        self.calls += 1
        if self.responses:
            return self.responses.pop(0)
        return FakeResp(200, "{}")


def drive(responses, **kwargs):
    """Run one request against the queued responses; return result, client, calls, elapsed."""
    client = R.Client("token", rps=40.0, concurrency=2)
    session = FakeSession(responses)
    client._session = session
    client._anon = session
    started = time.perf_counter()
    result = asyncio.run(client.request("POST", "/channels/1/messages", **kwargs))
    return result, client, session.calls, time.perf_counter() - started


KEY = "POST /channels/1/messages"


print("=== a window is a finite, bounded number ===")
check("a number passes through", R._window_seconds(2.5, 0.0) == 2.5)
check("a numeric string parses", R._window_seconds("3", 0.0) == 3.0)
check("a missing value is the default", R._window_seconds(None, 0.0) == 0.0)
check("junk is the default", R._window_seconds("soon", 1.0) == 1.0)
check("NaN is the default", R._window_seconds(float("nan"), 1.0) == 1.0)
check("infinity is the default", R._window_seconds(float("inf"), 1.0) == 1.0)
check("a negative window floors at zero", R._window_seconds(-5, 1.0) == 0.0)
check("a window past the ceiling is clamped",
      R._window_seconds(1e9, 1.0) == R.RATE_WINDOW_MAX, str(R._window_seconds(1e9, 1.0)))

print("=== headers that are not numbers are ignored, not absorbed ===")
client = R.Client("token")
client._absorb_headers(KEY, {"X-RateLimit-Limit": "5", "X-RateLimit-Remaining": "0",
                             "X-RateLimit-Reset-After": "inf"})
bucket = client._buckets[KEY]
check("an infinite reset leaves the window alone", bucket.reset_at == 0.0, str(bucket.reset_at))
check("but the bucket is still known", bucket.seen is True)
client._absorb_headers(KEY, {"X-RateLimit-Limit": "5", "X-RateLimit-Remaining": "0",
                             "X-RateLimit-Reset-After": "2"})
left = bucket.reset_at - time.perf_counter()
check("a real reset is honoured", 1.0 < left <= 2.0, f"{left:.2f}s")

print("=== a 429 body sets the window ===")
result, client, calls, elapsed = drive(
    [FakeResp(429, '{"retry_after": 2.0, "global": false}'), FakeResp(200, '{"id": "1"}')]
)
check("the retry succeeded", result == (200, {"id": "1"}), str(result))
check("it took two requests", calls == 2, str(calls))
check("the quoted window was waited", 1.8 <= elapsed < 3.5, f"{elapsed:.2f}s")
check("one 429 is counted", client.stats.ratelimited == 1, str(client.stats.ratelimited))

print("=== a proxy 429 with no JSON body uses Retry-After ===")
html = "<html><body><h1>429 Too Many Requests</h1></body></html>"
result, client, calls, elapsed = drive(
    [FakeResp(429, html, {"Retry-After": "1.5"}), FakeResp(200, "{}")]
)
check("the retry still succeeded", result[0] == 200, str(result))
check("the header window is used", 1.4 <= elapsed < 3.0, f"{elapsed:.2f}s")

print("=== a 429 with nothing usable still retries on a short default ===")
result, client, calls, elapsed = drive([FakeResp(429, "", {}), FakeResp(200, "{}")])
check("it retried", result[0] == 200, str(result))
check("the default is one second, not zero", 0.9 <= elapsed < 2.5, f"{elapsed:.2f}s")

print("=== an infinite retry_after cannot hang the run ===")
big = '{"retry_after": 1e400}'
check("the fixture really is infinity", math.isinf(json.loads(big)["retry_after"]))
result, client, calls, elapsed = drive([FakeResp(429, big), FakeResp(200, "{}")])
check("the retry completed", result[0] == 200, str(result))
check("it did not wait a lifetime", elapsed < 5.0, f"{elapsed:.2f}s")
check("NaN cannot reach the sleep", R._window_seconds(float("nan"), 1.0) == 1.0)

print("=== only a literal global flag slows the rate ===")


async def shrink_case():
    client = R.Client("token", rps=8.0)
    base = client.rps
    client._penalize(0.01, shrink=True)
    return base, client.rps


base, after = asyncio.run(shrink_case())
check("a global 429 shrinks the rate", after < base, f"{base} -> {after}")

result, client, calls, elapsed = drive(
    [FakeResp(429, '{"retry_after": 0.05, "global": "false"}'), FakeResp(200, "{}")]
)
check("the string form of global is not global", client.rps == client.base_rps,
      f"{client.base_rps} -> {client.rps}")

print()
print(f"failures: {fails}")
sys.exit(1 if fails else 0)
