"""
rest.py — token-agnostic Discord REST transport for the live bench.

The GUI modules run on discord.py, which only speaks the bot gateway. Live
testing needs the same endpoints driven from a plain token, so this module
reimplements the slice of the API that `functions/*.py` actually touch, with
the same governor/retry discipline as `functions/core.py`.

Design notes:
  * One aiohttp session per token, one semaphore, one governor. Route buckets
    come from Discord's `X-RateLimit-*` headers and are honoured exactly.
  * `Bot` scheme is added only when the token carries the bot flag, so the
    same code path drives user and bot tokens.
  * Every method returns `(status, payload)` or raises `RestError`; nothing
    here swallows a failure silently.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp

API = "https://discord.com/api/v10"

# The longest window a rate limit can legitimately ask for. Discord's own
# windows are seconds to a minute; anything past this is a proxy, a captive
# portal or a corrupted header, and waiting it out would look like a hang.
RATE_WINDOW_MAX = 180.0

# /users/@me/guilds returns at most 200 rows per page and takes `after` for the
# next one. Ten pages is 2000 guilds - past anything a bench drives - and the
# ceiling keeps a hostile or confused route from paging forever.
GUILD_PAGE = 200
GUILD_PAGES_MAX = 10

# Discord's user endpoints look at the browser fingerprint headers. These are
# a stable Chrome-on-Windows pair; the values are not secrets.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

def _window_seconds(value: Any, default: float = 1.0) -> float:
    """A rate-limit window in seconds, finite and bounded.

    Discord sends the wait in the 429 body as ``retry_after`` and in the header
    as ``Retry-After``; both can arrive as strings, and a proxy in front of the
    API can send a value far past any real window. A non-finite number reached
    ``asyncio.sleep``, which raises on NaN and never returns on infinity — one
    bad header stopped a whole run with a traceback about a float.
    """
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(seconds):
        return default
    return max(0.0, min(seconds, RATE_WINDOW_MAX))


_SUPER_PROPERTIES = {
    "os": "Windows",
    "browser": "Chrome",
    "device": "",
    "system_locale": "en-US",
    "browser_user_agent": _USER_AGENT,
    "browser_version": "131.0.0.0",
    "os_version": "10",
    "referrer": "",
    "referring_domain": "",
    "referrer_current": "",
    "referring_domain_current": "",
    "release_channel": "stable",
    "client_build_number": 350000,
    "client_event_source": None,
}


def _attachment_form(payload: Any, attachments: list[tuple[str, bytes, str]]) -> aiohttp.FormData:
    """Discord's multipart shape: `payload_json` first, then `files[0..n]`.

    The `attachments` array is filled in when the caller leaves it out, because
    Discord pairs each `files[i]` part with `attachments[i]` and silently drops
    an upload whose id does not appear there. aiohttp sets the boundary and the
    Content-Type header; passing our own would make the body unparseable.
    """
    body = dict(payload or {})
    if not body.get("attachments"):
        body["attachments"] = [
            {"id": str(index), "filename": filename}
            for index, (filename, _data, _ctype) in enumerate(attachments)
        ]

    form = aiohttp.FormData()
    form.add_field("payload_json", json.dumps(body), content_type="application/json")
    for index, (filename, data, content_type) in enumerate(attachments):
        form.add_field(
            f"files[{index}]",
            data,
            filename=filename,
            content_type=content_type or "application/octet-stream",
        )
    return form


class RestError(Exception):
    def __init__(self, status: int, payload: Any, method: str, route: str) -> None:
        self.status = status
        self.payload = payload
        self.method = method
        self.route = route
        super().__init__(f"{method} {route} -> {status}: {str(payload)[:200]}")


@dataclass
class Bucket:
    limit: int = 0            # 0 = no headers observed yet
    remaining: int = 0
    reset_at: float = 0.0
    seen: bool = False        # Discord only sends these on some routes
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class Stats:
    requests: int = 0
    ok: int = 0
    not_found: int = 0
    forbidden: int = 0
    ratelimited: int = 0
    errors: int = 0
    retries: int = 0
    started: float = field(default_factory=time.perf_counter)

    # (route_key, status, latency_ms) — capped so a 10k-request run stays light
    timings: list[tuple[str, int, float]] = field(default_factory=list)
    _CAP: int = 200_000

    def record(self, route: str, status: int, ms: float) -> None:
        if len(self.timings) < self._CAP:
            self.timings.append((route, status, ms))

    def as_dict(self) -> dict[str, Any]:
        elapsed = max(time.perf_counter() - self.started, 1e-6)
        return {
            "requests": self.requests,
            "ok": self.ok,
            "404": self.not_found,
            "403": self.forbidden,
            "429": self.ratelimited,
            "errors": self.errors,
            "retries": self.retries,
            "rps": round(self.requests / elapsed, 2),
            "achieved_rps": round(self.ok / elapsed, 2),
            "elapsed_s": round(elapsed, 2),
        }

    def profile(self) -> dict[str, Any]:
        """Latency percentiles plus the routes that actually cost the run."""
        if not self.timings:
            return {"samples": 0}

        def pct(values: list[float], p: float) -> float:
            if not values:
                return 0.0
            ordered = sorted(values)
            index = min(len(ordered) - 1, int(round((p / 100.0) * (len(ordered) - 1))))
            return round(ordered[index], 2)

        latencies = [ms for _r, _s, ms in self.timings]
        by_route: dict[str, list[float]] = {}
        for route, _status, ms in self.timings:
            by_route.setdefault(route, []).append(ms)

        routes = [
            {
                "route": route,
                "count": len(samples),
                "p50_ms": pct(samples, 50),
                "p95_ms": pct(samples, 95),
                "max_ms": round(max(samples), 2),
            }
            for route, samples in by_route.items()
        ]
        routes.sort(key=lambda r: r["count"], reverse=True)
        slowest = sorted(routes, key=lambda r: r["p95_ms"], reverse=True)[:8]

        return {
            "samples": len(latencies),
            "p50_ms": pct(latencies, 50),
            "p95_ms": pct(latencies, 95),
            "p99_ms": pct(latencies, 99),
            "mean_ms": round(sum(latencies) / len(latencies), 2),
            "max_ms": round(max(latencies), 2),
            "routes": routes[:16],
            "slowest": slowest,
        }


class Client:
    """One token, one session, one governor."""

    def __init__(
        self,
        token: str,
        *,
        label: str = "client",
        is_bot: bool = False,
        rps: float = 8.0,
        concurrency: int = 6,
        timeout: float = 20.0,
    ) -> None:
        self.token = token.strip()
        self.label = label
        self.is_bot = is_bot
        self.base_rps = max(1.0, float(rps))
        self.rps = self.base_rps
        self.stats = Stats()
        self.me: dict = {}

        self._sem = asyncio.Semaphore(max(1, concurrency))
        self._buckets: dict[str, Bucket] = {}
        # Token bucket, not a slot pacer: bursts drain the reserve and the
        # refill rate is the only hard ceiling, so a 40-channel fan-out is not
        # serialised into one request per slot interval.
        self._tokens = float(self.base_rps)
        self._capacity = max(4.0, self.base_rps * 0.5)
        self._last_refill = time.perf_counter()
        self._penalty_until = 0.0
        self._session: aiohttp.ClientSession | None = None
        self._anon: aiohttp.ClientSession | None = None
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._lock = asyncio.Lock()

    # -- lifecycle ---------------------------------------------------------
    async def __aenter__(self) -> "Client":
        headers = self._headers_for(self.is_bot)
        connector = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300)
        self._session = aiohttp.ClientSession(
            headers=headers, timeout=self._timeout, connector=connector
        )
        # Webhook executions carry their token in the path and reject both a
        # bearer header and the browser-origin headers. A separate bare session
        # is the only reliable way to drop session-level headers in aiohttp.
        self._anon = aiohttp.ClientSession(
            headers={"User-Agent": _USER_AGENT},
            timeout=self._timeout,
            connector=aiohttp.TCPConnector(limit=16, ttl_dns_cache=300),
        )
        return self

    async def __aexit__(self, *exc: Any) -> None:
        for session in (self._session, self._anon):
            if session and not session.closed:
                await session.close()

    # -- pacing ------------------------------------------------------------
    async def _pace(self) -> None:
        """Charge one token, waiting only for the refill that is missing."""
        while True:
            async with self._lock:
                now = time.perf_counter()
                if self._penalty_until > now:
                    wait = self._penalty_until - now
                else:
                    self._tokens = min(
                        self._capacity, self._tokens + (now - self._last_refill) * self.rps
                    )
                    self._last_refill = now
                    if self._tokens >= 1.0:
                        self._tokens -= 1.0
                        return
                    wait = (1.0 - self._tokens) / max(self.rps, 0.1)
            # Jitter spreads the wake-up herd; without it every waiter fires on
            # the same tick and the first one back in gets the next 429.
            await asyncio.sleep(max(wait, 0.001) + random.uniform(0.0, 0.015))

    def _penalize(self, retry_after: float, shrink: bool = False) -> None:
        """Absorb a 429.

        The window itself is always honoured. The *rate* only shrinks on a true
        `global: true` 429 — a user-scope window already tells us exactly when
        to resume, and cutting rps on each one collapses the governor to its
        floor within twenty hits, which is what starves the run.
        """
        wait = max(0.2, _window_seconds(retry_after, 1.0))
        self._penalty_until = max(self._penalty_until, time.perf_counter() + wait)
        if shrink:
            self._tokens = 0.0
            self.rps = max(1.0, self.rps * 0.8)
            self._capacity = max(4.0, self.rps * 0.5)
            asyncio.get_running_loop().call_later(wait + 3.0, self._recover)

    def _recover(self) -> None:
        self.rps = min(self.base_rps, max(self.rps * 1.35, self.rps + 0.5))
        self._capacity = max(4.0, self.rps * 0.5)

    @staticmethod
    def _bucket_key(method: str, route: str) -> str:
        """Bucket key is the full route.

        Discord's major parameters include the channel id on every message
        route, so collapsing it merges ten independent buckets into one and the
        last response's `remaining: 1` then throttles the whole fan-out.
        Over-splitting is safe; over-merging stalls the run.
        """
        return f"{method.upper()} {route.split('?')[0]}"

    # -- core request ------------------------------------------------------
    async def request(
        self,
        method: str,
        route: str,
        *,
        json_body: Any = None,
        params: dict | None = None,
        auth: bool = True,
        attempts: int = 20,
        reason: str | None = None,
        attachments: list[tuple[str, bytes, str]] | None = None,
    ) -> tuple[int, Any]:
        if self._session is None:
            raise RuntimeError("Client used outside its context manager")

        key = self._bucket_key(method, route)
        url = f"{API}{route}"
        headers: dict[str, str] = {}
        if reason:
            headers["X-Audit-Log-Reason"] = (
                reason.encode("utf-8")[:400].decode("utf-8", "ignore")
            )
        session = self._session if auth else self._anon
        assert session is not None

        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            bucket = self._buckets.setdefault(key, Bucket())
            # Only honour a bucket that has actually reported its numbers;
            # inventing a limit stalls the fan-out at the first route.
            if bucket.seen:
                async with bucket.lock:
                    now = time.perf_counter()
                    if bucket.remaining <= 0 and bucket.reset_at > now:
                        # `reset_at` comes from a header. A proxy in front of the
                        # API can send a window far past any real one, and
                        # sleeping it out makes the route look hung; the retry
                        # re-reads the real window when it lands.
                        await asyncio.sleep(
                            min(bucket.reset_at - now, RATE_WINDOW_MAX)
                        )
            await self._pace()
            t0 = time.perf_counter()
            async with self._sem:
                self.stats.requests += 1
                # aiohttp consumes a FormData, so a retry gets a fresh one.
                form = _attachment_form(json_body, attachments) if attachments else None
                try:
                    async with session.request(
                        method,
                        url,
                        json=None if form is not None else (json_body if json_body is not None else None),
                        data=form,
                        params=params,
                        headers=headers,
                    ) as resp:
                        status = resp.status
                        self.stats.record(key, status, (time.perf_counter() - t0) * 1000.0)
                        async with bucket.lock:
                            self._absorb_headers(key, resp.headers)

                        if resp.status == 204:
                            text = ""
                        else:
                            text = await resp.text()

                        if status == 429:
                            self.stats.ratelimited += 1
                            wait = 0.0
                            is_global = False
                            scope = (resp.headers.get("X-RateLimit-Scope") or "").lower()
                            try:
                                body = json.loads(text)
                            except ValueError:
                                body = None
                            if isinstance(body, dict):
                                wait = _window_seconds(body.get("retry_after"), 0.0)
                                is_global = body.get("global") is True
                                last_exc = RestError(status, body, method, route)
                            else:
                                last_exc = RestError(status, text, method, route)
                            if not wait:
                                # A proxy or a captive portal answers 429 with an
                                # HTML page and no JSON body; the header is the
                                # only window it gives.
                                wait = _window_seconds(resp.headers.get("Retry-After"), 0.0)
                            if not wait:
                                wait = 1.0

                            # `scope: user` is one shared write bucket for the
                            # whole account — measured at ~9 writes per 1.2 s on
                            # a user token, regardless of how many channels are
                            # in flight. It must gate globally or the herd just
                            # re-trips it.
                            if is_global:
                                self._penalize(wait, shrink=True)
                            elif scope in ("user", "global"):
                                # One shared account bucket: honour the window,
                                # leave the rate alone.
                                self._penalize(wait, shrink=False)
                            else:
                                async with bucket.lock:
                                    bucket.seen = True
                                    bucket.remaining = 0
                                    bucket.reset_at = time.perf_counter() + wait

                            self.stats.retries += 1
                            await asyncio.sleep(min(wait, 0.25) + 0.05)
                            continue

                        payload: Any = None
                        if text:
                            try:
                                payload = json.loads(text)
                            except ValueError:
                                payload = text

                        if status in (200, 201, 202, 204):
                            self.stats.ok += 1
                            return status, payload
                        if status == 404:
                            self.stats.not_found += 1
                            raise RestError(status, payload, method, route)
                        if status == 403:
                            self.stats.forbidden += 1
                            raise RestError(status, payload, method, route)
                        if 500 <= status < 600:
                            self.stats.errors += 1
                            self.stats.retries += 1
                            await asyncio.sleep(min(0.4 * (2 ** attempt), 8.0))
                            last_exc = RestError(status, payload, method, route)
                            continue
                        self.stats.errors += 1
                        raise RestError(status, payload, method, route)
                except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    last_exc = exc
                    self.stats.errors += 1
                    self.stats.retries += 1
                    await asyncio.sleep(min(0.4 * (2 ** attempt), 8.0))
                    continue

        if last_exc:
            raise last_exc
        raise RestError(0, "exhausted", method, route)

    def _absorb_headers(self, key: str, headers: Any) -> None:
        bucket = self._buckets.setdefault(key, Bucket())
        try:
            limit = headers.get("X-RateLimit-Limit")
            remaining = headers.get("X-RateLimit-Remaining")
            reset_after = headers.get("X-RateLimit-Reset-After")
            if limit is None and remaining is None:
                return
            if limit:
                bucket.limit = max(1, int(float(limit)))
            if remaining is not None:
                bucket.remaining = max(0, int(float(remaining)))
            if reset_after:
                window = _window_seconds(reset_after, 0.0)
                if window:
                    bucket.reset_at = time.perf_counter() + window
            bucket.seen = True
        except Exception:
            pass

    # -- safe wrappers -----------------------------------------------------
    async def try_request(self, method: str, route: str, **kw: Any) -> Any:
        """Return the payload, `True` for a bodiless success, `None` on 403/404.

        A 204 has no body, so a plain payload return would be indistinguishable
        from a swallowed 404. Callers test `is not None`, which stays honest.
        """
        try:
            _status, payload = await self.request(method, route, **kw)
            return True if payload is None or payload == "" else payload
        except RestError as exc:
            if exc.status in (403, 404):
                return None
            raise

    # -- identity ----------------------------------------------------------
    def _headers_for(self, is_bot: bool) -> dict[str, str]:
        if is_bot:
            # Bots reject the browser fingerprint headers and the raw scheme.
            return {
                "Authorization": f"Bot {self.token}",
                "User-Agent": "DiscordBot (https://github.com/nukecord, 1.0)",
                "Accept": "*/*",
            }
        return {
            "Authorization": self.token,
            "User-Agent": _USER_AGENT,
            "X-Super-Properties": base64.b64encode(
                json.dumps(_SUPER_PROPERTIES).encode()
            ).decode(),
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": "https://discord.com",
            "Referer": "https://discord.com/channels/@me",
        }

    async def _swap_scheme(self, is_bot: bool) -> None:
        """Rewrite the live session headers in place when the scheme was wrong."""
        self.is_bot = is_bot
        if self._session and not self._session.closed:
            self._session.headers.clear()
            self._session.headers.update(self._headers_for(is_bot))

    async def identify(self) -> dict:
        try:
            status, me = await self.request("GET", "/users/@me", attempts=1)
        except RestError as exc:
            if exc.status != 401:
                raise
            # A bot token sent without the `Bot ` scheme answers 401, and the
            # token itself carries no marker, so probe the other scheme once.
            await self._swap_scheme(True)
            status, me = await self.request("GET", "/users/@me", attempts=2)

        if status != 200 or not isinstance(me, dict):
            raise RestError(status, me, "GET", "/users/@me")

        is_bot = bool(me.get("bot"))
        if is_bot != self.is_bot:
            await self._swap_scheme(is_bot)
        me["_is_bot"] = is_bot
        self.me = me
        return me

    async def guilds(self, with_counts: bool = False) -> list[dict]:
        """Every guild this token is in, page by page.

        `/users/@me/guilds` caps a page at 200 and takes `after` for the next
        one. Asking once and treating the answer as the whole list is how a
        panel reports a bot as absent from a guild it is standing in - the
        row is on page two. The loop stops on a short page, on a page that
        added nothing new (a bot token's route ignores `after`), or on a
        repeated cursor, so a server that does not paginate cannot spin.
        """
        out: list[dict] = []
        seen: set[str] = set()
        after: str | None = None
        for _page in range(GUILD_PAGES_MAX):
            params: dict[str, Any] = {"limit": GUILD_PAGE}
            if with_counts:
                # approximate_member_count only arrives when asked for.
                params["with_counts"] = "true"
            if after:
                params["after"] = after
            payload = await self.try_request("GET", "/users/@me/guilds", params=params)
            # try_request hands back None on 403/404 and True for a bodiless
            # success; neither is a page, and neither means "empty account".
            if not isinstance(payload, list):
                break
            added = 0
            for row in payload:
                if not isinstance(row, dict):
                    continue
                guild_id = str(row.get("id") or "")
                if not guild_id or guild_id in seen:
                    continue
                seen.add(guild_id)
                out.append(row)
                added += 1
            if len(payload) < GUILD_PAGE or added == 0:
                break
            tail = str(out[-1].get("id") or "")
            if not tail or tail == after:
                break
            after = tail
        return out

