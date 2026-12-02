"""
core.py — shared runtime for every Nukecord attack module.

The per-module ``asyncio.gather(*[f(x) for x in ...])`` pattern that the
original modules used breaks in two predictable ways:

1. Unbounded fan-out. A guild with 250 channels, 400 threads and 90 000
   members allocates one coroutine and one HTTP task per item. discord.py's
   internal per-bucket queues then grow faster than they drain, memory
   balloons, and the process either stalls or trips the global bucket.
2. Blind retries. Retrying by awaiting the same coroutine object twice
   raises ``RuntimeError: cannot reuse already awaited coroutine``; retrying
   immediately after a 429 burns the next window and extends the penalty.

Everything here is bounded by a hard semaphore, every retry builds a fresh
coroutine, and 429s feed an adaptive token bucket instead of a fixed sleep.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from typing import Any, Awaitable, Callable, Iterable, Sequence, TypeVar

import discord

T = TypeVar("T")

__all__ = [
    "FAILED",
    "GONE",
    "GOVERNOR",
    "Governor",
    "RATELIMIT_PROBE",
    "RATELIMIT_WAIT",
    "THROUGHPUT",
    "Throughput",
    "all_members",
    "bind_client",
    "bounded_map",
    "call",
    "channel_snapshot",
    "clear_ratelimits",
    "env_float",
    "env_int",
    "giveups",
    "in_scope",
    "log",
    "pick",
    "render",
    "report_giveups",
    "scope_ids",
    "scope_line",
    "sendable_text_channels",
    "target_guilds",
]


class _Failed:
    """Sentinel returned by :func:`call` when an operation gives up."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<failed>"

    def __bool__(self) -> bool:
        return False


FAILED = _Failed()


class _Gone:
    """Sentinel returned by ``call(gone_ok=True)`` when the object was absent.

    A delete that answers 404 asked for the object to not exist, and it does
    not exist. Truthy on purpose: ``bounded_map`` counts it as done.
    """

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<gone>"

    def __bool__(self) -> bool:
        return True


GONE = _Gone()


# Every knob below is an operator override: documented in README.md/GUIDE.md and
# typed by hand in a shell or inherited from a launcher. A module-level `int(os
# .environ[...])` raises before the module exists, and every module imports this
# file - one bad character in the environment stopped a whole run with a
# traceback about a string. Junk reads as the default instead.
NUMBER_ERRORS = (TypeError, ValueError, OverflowError)


def env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    """Integer env knob, clamped when bounds are given. Junk reads as ``default``."""
    try:
        value = int(os.environ.get(name, default))
    except NUMBER_ERRORS:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def env_float(name: str, default: float, minimum: float | None = None) -> float:
    """Float env knob, floored when a bound is given. Junk reads as ``default``."""
    try:
        value = float(os.environ.get(name, default))
    except NUMBER_ERRORS:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value

# A guild-level bucket can hand back a retry_after in the thousands of seconds
# (a rename/icon PATCH after repeated edits). discord.py would sleep it out
# inside the call, so a single rebrand froze a whole nuke for 22 minutes. Past
# this ceiling the 429 surfaces as RateLimited, call() gives up, and the module
# moves on to the work that still matters.
RATELIMIT_WAIT = 60.0

# A bucket Discord says is longer than RATELIMIT_WAIT gets a bounded probe
# before the call is abandoned. Measured on a live guild (2026-11-29): the
# channel-create route answered 429 with retry_after=86400 after a wipe, then
# accepted a create 0.3s later. The advertised number is a punishment, not a
# drain time, and honouring it literally throws away work that would have
# landed. The probe costs one sleep; a real day-long block costs the same sleep
# and then still refuses.
RATELIMIT_PROBE = env_float("NUKE_PROBE", 10.0)

# How many probe windows one label may open before its block counts as real.
# Two is enough: a punishment timer clears inside the first window, and a
# genuine 24h ban has not moved by the second.
PROBE_TRIES = 2

# label -> monotonic instant the shared probe window closes. Several workers hit
# the same closed bucket at once and must wait on one window together; giving
# each its own probe is what turned a live 250-channel run into one channel.
_PROBE_WINDOW: dict[str, float] = {}
_PROBE_LEFT: dict[str, int] = {}

# How many calls this process has abandoned to a bucket longer than the ceiling.
# A phase that sees this number move knows the bucket is closed and can stop
# asking instead of spending its whole budget on give-ups.
_GAVE_UP = [0]


def giveups() -> int:
    """Calls abandoned because their bucket was longer than RATELIMIT_WAIT."""
    return _GAVE_UP[0]


def report_giveups(tag: str) -> int:
    """One line at the end of a run when buckets ate calls.

    Without it a run that lost half its channel creates still prints
    "complete", and the operator reads that as success.
    """
    count = _GAVE_UP[0]
    if count:
        log(tag, f"{count} call(s) abandoned — bucket longer than "
                 f"{RATELIMIT_WAIT:.0f}s even after the {RATELIMIT_PROBE:.0f}s probe")
    return count

# Why a call came back FAILED. Forbidden is terminal and quiet on purpose - a
# run that bans a server's owner would otherwise print a line per member - but
# a silent FAILED leaves the panel saying "1 failed" with no reason, which is
# the one thing the operator needs. The first few refusals per label speak.
_TERMINAL_WHY: dict[str, int] = {}
_TERMINAL_LIMIT = 3


def _note_terminal(label: str, what: str) -> None:
    """Say why the first few terminal refusals per label happened, then hush."""
    key = f"{label}|{what}"
    seen = _TERMINAL_WHY.get(key, 0) + 1
    _TERMINAL_WHY[key] = seen
    if seen <= _TERMINAL_LIMIT and label:
        log(label, f"{what} (first {_TERMINAL_LIMIT} per label, then quiet)")


async def _probe_long_bucket(label: str, delay: float) -> bool:
    """Wait out a long advertised bucket with every sibling, then say retry.

    Discord advertises retry_after=86400 on the channel-create route after a
    mass wipe and then serves the very next create 0.3s later. Honouring the
    number throws the whole phase away; ignoring it hammers a closed door.

    So the process keeps one window per label. The first worker to hit a long
    429 opens the window and sleeps it; every other worker that lands in the
    same window waits it out *with* them and retries too. The old shape gave
    the first worker a probe and handed everyone else a silent failure, which
    is exactly how a 250-channel pass ended with one channel built and 249
    corpses: one probe, fifteen instant give-ups, and a bucket that had been
    open the whole time.

    Returns True to retry the call, False when the label has spent its probes
    and the block is real.
    """
    now = time.monotonic()
    deadline = _PROBE_WINDOW.get(label, 0.0)
    if deadline > now:
        # A sibling already opened a window. The route reopens for the whole
        # process at once, so waiting with them is the correct move.
        await asyncio.sleep(deadline - now)
        return True

    left = _PROBE_LEFT.get(label, PROBE_TRIES)
    if left <= 0:
        return False
    _PROBE_LEFT[label] = left - 1
    window = min(delay, RATELIMIT_PROBE)
    _PROBE_WINDOW[label] = now + window
    dropped = clear_ratelimits()
    if label:
        suffix = f", dropped {dropped} cached bucket(s)" if dropped else ""
        log(label, f"bucket reports {int(delay)}s — probing {window:.0f}s "
                   f"({left} probe(s) left{suffix})")
    await asyncio.sleep(window)
    return True


def _bucket_open(label: str) -> None:
    """A call got through, so the route is live: refund this label's probes.

    Without the refund a long healthy run would slowly spend its probe budget
    on unrelated refusals and then be unable to probe the one that mattered.
    """
    if label in _PROBE_LEFT or label in _PROBE_WINDOW:
        _PROBE_LEFT.pop(label, None)
        _PROBE_WINDOW.pop(label, None)


# The bot whose local rate-limit cache the probe needs to drop. Registered once
# per process at ``on_ready``; a module that never binds still runs, it just
# cannot clear the cache and falls back to plain probing.
_CLIENT: list[Any] = []


def bind_client(bot: Any) -> None:
    """Tell the probe which client owns the rate-limit cache."""
    _CLIENT[:] = [bot]


def _patch_ratelimit_expiry() -> None:
    """Stop discord.py from shutting itself out on a live bucket.

    Measured on a real create response after a mass wipe (2026-11-29):

        x-ratelimit-limit: 2000
        x-ratelimit-remaining: 1550
        x-ratelimit-reset-after: 80279.861

    Fifteen hundred and fifty tokens still in the bucket, and discord.py's
    ``Ratelimit.acquire`` raises ``RateLimited(80279)`` anyway: it compares the
    bucket's expiry against ``max_ratelimit_timeout`` before it ever looks at
    ``remaining``. The client then refuses every create locally for 22 hours
    while the server would have served all of them.

    So when tokens remain, the expiry is clamped to the client's own ceiling.
    Nothing is hidden: a genuinely empty bucket still reports ``remaining: 0``
    and still sleeps out its reset through the normal path, and any request
    that does go out and gets a 429 lands in ``call()``'s probe like any other.
    """
    try:
        from discord.http import Ratelimit
    except Exception:  # pragma: no cover - discord.py is a hard dependency
        return
    if getattr(Ratelimit, "_nukecord_patched", False):
        return
    original = Ratelimit.update

    def update(self, response, *, use_clock: bool = False) -> None:
        original(self, response, use_clock=use_clock)
        # The advertised reset is the length of the window, not how long the
        # tokens take to come back: the channel-create bucket reports a 22-hour
        # window while holding 1550 of 2000 tokens. discord.py reads that as
        # "blocked for 22 hours" in both acquire() and _refresh(), so while
        # tokens remain the window is capped at the client's own ceiling.
        # A genuinely empty bucket still reports remaining: 0 and still waits
        # out its reset through the normal path.
        if self.remaining > 0:
            ceiling = self._max_ratelimit_timeout or 30.0
            if self.reset_after > ceiling:
                self.reset_after = ceiling
            if self.expires is not None:
                horizon = self._loop.time() + ceiling
                if self.expires > horizon:
                    self.expires = horizon

    Ratelimit.update = update  # type: ignore[method-assign]
    Ratelimit._nukecord_patched = True  # type: ignore[attr-defined]


_patch_ratelimit_expiry()


def clear_ratelimits() -> int:
    """Drop discord.py's cached bucket state so the next call really asks.

    This is the bug that made a 250-channel pass build one channel. Discord
    answers a create after a mass wipe with 201 and the headers
    ``X-Ratelimit-Remaining: 0`` / ``X-Ratelimit-Reset-After: 86400``. discord.py
    stores that reset as the bucket's expiry and, on the next acquire, raises
    ``RateLimited(86400)`` from its own cache without a packet leaving the
    process. The server was open the whole time — measured: a raw REST create
    landed 0.3s later, and 60 parallel creates landed with no refusals.

    So a long advertised bucket is not proof of anything until the cache is
    gone and the request actually goes out. Returns how many buckets were
    dropped, which is also the number of routes that now have to relearn their
    limits — cheap, since Discord sends the headers on every response.
    """
    http = getattr(_CLIENT[0], "http", None) if _CLIENT else None
    buckets = getattr(http, "_buckets", None)
    if not isinstance(buckets, dict):
        return 0
    dropped = len(buckets)
    buckets.clear()
    global_over = getattr(http, "_global_over", None)
    if global_over is not None:
        try:
            global_over.set()
        except Exception:
            pass
    return dropped


def log(tag: str, message: str) -> None:
    """Unbuffered line so the GUI console sees progress immediately."""
    print(f"{tag} {message}", flush=True)


def render(template: str, index: int = 0) -> str:
    """Expand the name pool placeholders used across modules."""
    text = str(template or "")
    if "{date}" in text or "{time}" in text or "{unix}" in text:
        now = time.time()
        stamp = time.localtime(now)
        text = (
            text.replace("{date}", time.strftime("%Y-%m-%d", stamp))
            .replace("{time}", time.strftime("%H:%M:%S", stamp))
            .replace("{unix}", str(int(now)))
        )
    return (
        text.replace("{rand}", str(random.randint(1000, 9999)))
        .replace("{i}", str(index))
        .replace("{n}", str(index + 1))
    )


def pick(pool: Sequence[str], fallback: str = "") -> str:
    if pool:
        return random.choice(list(pool))
    return fallback


class Governor:
    """Adaptive token bucket shared by every task in the process.

    Discord's per-bot global limit is 50 req/s. A slot pacer (one request every
    1/rps seconds) is the wrong shape for this work: a channel burst of five
    messages should leave *now*, not queue behind 200 ms of spacing. A token
    bucket with a real burst reserve drains the whole reserve immediately and
    then refills at the sustained rate, so the request stream is as dense as
    the limit allows without ever letting the bucket run dry.

    The ceiling is 48, not 50: the last two requests per second are headroom
    for gateway traffic that shares the same bot token.
    """

    def __init__(self, rps: int = 45) -> None:
        self._base = float(max(2, min(int(rps), 48)))
        self._rps = self._base
        self._tokens = self._base
        self._capacity = max(8.0, self._base)
        self._last = 0.0
        self._penalty_until = 0.0
        self._lock = asyncio.Lock()
        self.penalties = 0

    @property
    def rps(self) -> float:
        return self._rps

    def _refill(self, now: float) -> None:
        if self._last:
            elapsed = now - self._last
            if elapsed > 0:
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rps)
        self._last = now

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = asyncio.get_running_loop().time()
                self._refill(now)
                if now < self._penalty_until:
                    wait = self._penalty_until - now
                elif self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                else:
                    wait = (1.0 - self._tokens) / self._rps
            await asyncio.sleep(max(0.001, min(wait, 1.0)))

    def penalize(self, retry_after: float) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        # Cap the hard stop. Discord's per-channel and per-guild buckets hand out
        # retry_after values in the hundreds of seconds (thread creation is 289),
        # and honouring one of those literally parks the whole fleet — every
        # other phase included — behind a single channel operation. The rate cut
        # plus a 45-second pause is real backpressure; the phase retries later.
        wait = max(1.0, min(float(retry_after or 1.0), 45.0))
        # One 429 burst is one event. Compounding the cut for every request that
        # lands in the same window is what collapses the bucket to single
        # digits; only the first hit in a window lowers the rate.
        first_hit = now >= self._penalty_until
        self._penalty_until = max(self._penalty_until, now + wait)
        if first_hit:
            self._rps = max(6.0, self._rps * 0.8)
            loop.call_later(wait, self._recover_step)
        self._tokens = 0.0
        self.penalties += 1

    def _recover_step(self) -> None:
        self._rps = min(self._base, self._rps * 1.25)

    def reward(self) -> None:
        """Called from the send path on a success streak."""
        if self._rps < self._base:
            self._rps = min(self._base, self._rps * 1.05)


def _env_ceiling(name: str, default: int) -> int:
    """The governor's request ceiling, floored at 2 and capped at 48.

    `NUKE_RPS` is documented as an operator override, which means it is typed by
    hand: `NUKE_RPS=fast` used to raise ValueError from the module-level
    `int(...)` below, and `core` is imported by every module, so one bad
    character in the environment stopped the whole run before it connected.
    Junk now reads as the default.
    """
    return env_int(name, default, 2, 48)


GOVERNOR = Governor(_env_ceiling("NUKE_RPS", 48))


class Throughput:
    """Rolling delivery meter. Cheap enough to call on every send.

    Two kinds are tracked: ``req`` for anything that leaves the process, and
    ``ping`` for a message that mentions ``@everyone``/``@here`` — the number
    the console prints when an operator asks how fast it is actually going.
    """

    def __init__(self, window: float = 8.0) -> None:
        self.window = float(window)
        self.total: dict[str, int] = {"req": 0, "ping": 0, "fail": 0}
        self._events: list[tuple[float, str]] = []

    def record(self, kind: str = "req", n: int = 1) -> None:
        if n <= 0:
            return
        self.total[kind] = self.total.get(kind, 0) + n
        now = time.perf_counter()
        self._events.append((now, kind))
        if len(self._events) > 20000:
            self._trim(now)

    def _trim(self, now: float) -> None:
        cutoff = now - self.window
        self._events = [event for event in self._events if event[0] >= cutoff]

    def rate(self, kind: str = "req") -> float:
        now = time.perf_counter()
        self._trim(now)
        recent = [event for event in self._events if event[1] == kind and event[0] >= now - self.window]
        if len(recent) < 2:
            return 0.0
        span = recent[-1][0] - recent[0][0]
        return (len(recent) - 1) / span if span > 0.05 else 0.0

    def snapshot(self) -> dict[str, float]:
        return {
            "req_total": float(self.total.get("req", 0)),
            "ping_total": float(self.total.get("ping", 0)),
            "fail_total": float(self.total.get("fail", 0)),
            "req_rate": round(self.rate("req"), 1),
            "ping_rate": round(self.rate("ping"), 1),
        }


THROUGHPUT = Throughput()

# Success streak shared by every coroutine; only its low bits matter, so a plain
# list beats a lock here.
_SUCCESS = [0]


def _retry_after(exc: discord.HTTPException) -> float:
    """The 429 wait in seconds, bounded to [0.5, 300].

    Two sources, neither typed: the `Retry-After` header and the exception's own
    `retry_after`, which comes straight out of the response JSON. The header
    read was guarded and the fallback was not, so a proxy answering with
    `"retry_after": "later"` raised ValueError from the one line that exists to
    back off — and took the request with it.
    """
    try:
        header = exc.response.headers.get("Retry-After") if exc.response else None
        if header:
            return min(max(0.5, float(header)), 300.0)
    except (AttributeError, TypeError, ValueError):
        pass
    try:
        return min(max(0.5, float(getattr(exc, "retry_after", 2.0) or 2.0)), 300.0)
    except (TypeError, ValueError):
        return 2.0


async def call(
    func: Callable[[], Awaitable[T]],
    *,
    attempts: int = 5,
    label: str = "",
    gone_ok: bool = False,
) -> T | _Failed:
    """Await ``func()`` under the governor with transient-failure retries.

    ``func`` must build and return a *fresh* coroutine. Forbidden/NotFound
    are terminal and return :data:`FAILED` without noise; 5xx and network
    errors back off exponentially; 429s are fed back into the governor.

    ``gone_ok`` is for deletes. A concurrent delete of a parent channel takes
    its threads with it, so the thread deletes then answer 404 for something
    that is already absent - the goal state. With the flag set, a NotFound
    returns :data:`GONE`, which reads as done to ``bounded_map``.
    """
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        await GOVERNOR.acquire()
        try:
            result = await func()
            THROUGHPUT.record("req")
            _SUCCESS[0] += 1
            _bucket_open(label)
            if _SUCCESS[0] % 64 == 0:
                GOVERNOR.reward()
            return result
        except discord.RateLimited as exc:
            delay = _retry_after(exc) + 0.25
            if delay > RATELIMIT_WAIT:
                # The bucket is longer than anything worth waiting out — unless
                # Discord is lying about it, which it does on channel create.
                # Probe once, then decide.
                if await _probe_long_bucket(label, delay):
                    continue
                if label:
                    log(label, f"bucket still closed after {PROBE_TRIES} probes "
                               f"({int(delay)}s advertised) — gave up on this call")
                _GAVE_UP[0] += 1
                THROUGHPUT.record("fail")
                return FAILED
            GOVERNOR.penalize(delay)
            # No extra sleep: the governor already refuses to hand out a token
            # until the penalty window closes, so sleeping here only doubles
            # this coroutine's wait without protecting the bucket.
            await asyncio.sleep(0.05)
        except (discord.Forbidden, discord.NotFound) as exc:
            # Terminal: retrying cannot fix a refusal. A NotFound on a delete is
            # not a failure at all - a parent channel, another bot, or the
            # previous cycle already removed it - so a caller that is deleting
            # passes gone_ok and gets GONE, which counts as done.
            if gone_ok and isinstance(exc, discord.NotFound):
                return GONE
            what = "refused" if isinstance(exc, discord.Forbidden) else "gone"
            _note_terminal(label, f"{what}: {str(exc)[:120]}")
            return FAILED
        except discord.HTTPException as exc:
            last = exc
            if exc.status == 429:
                delay = _retry_after(exc)
                if delay > RATELIMIT_WAIT:
                    if await _probe_long_bucket(label, delay):
                        continue
                    if label:
                        log(label, f"bucket still closed after {PROBE_TRIES} probes "
                                   f"({int(delay)}s advertised) — gave up on this call")
                    _GAVE_UP[0] += 1
                    THROUGHPUT.record("fail")
                    return FAILED
                GOVERNOR.penalize(delay)
                await asyncio.sleep(0.05)
                continue
            if 500 <= int(exc.status) < 600:
                await asyncio.sleep(min(0.25 * (2 ** attempt), 6.0))
                continue
            if label:
                log(label, f"HTTP {exc.status}: {str(exc)[:160]}")
            THROUGHPUT.record("fail")
            return FAILED
        except (asyncio.TimeoutError, OSError) as exc:
            last = exc
            await asyncio.sleep(min(0.25 * (2 ** attempt), 6.0))
    if label and last is not None:
        log(label, f"gave up after {attempts} attempts: {last}")
    THROUGHPUT.record("fail")
    return FAILED


async def bounded_map(
    func: Callable[[T], Awaitable[Any]],
    items: Iterable[T],
    *,
    concurrency: int = 12,
    label: str = "task",
    progress_every: int = 250,
) -> tuple[int, int]:
    """Fan out ``func`` over ``items`` with a hard concurrency ceiling.

    A bounded queue feeds ``concurrency`` workers, so the process never holds
    more than ``concurrency * 5`` pending items no matter how large the input
    iterable is. Returns ``(ok, failed)``; exceptions are counted, never
    re-raised, so one dead guild cannot abort the run.
    """
    concurrency = max(1, int(concurrency))
    total: int | None = len(items) if hasattr(items, "__len__") else None  # type: ignore[arg-type]

    queue: asyncio.Queue = asyncio.Queue(maxsize=concurrency * 4)
    stop = object()
    ok = fail = done = 0

    async def worker() -> None:
        nonlocal ok, fail, done
        while True:
            item = await queue.get()
            try:
                if item is stop:
                    return
                try:
                    result = await func(item)
                    if result is False or result is FAILED:
                        fail += 1
                    else:
                        ok += 1
                except Exception as exc:
                    fail += 1
                    # Silent swallowing is how a bookkeeping bug looks exactly
                    # like a Discord refusal. Name the first few; a run that
                    # fails 400 times still only prints three.
                    if fail <= 3:
                        log(label, f"task failed: {type(exc).__name__}: {str(exc)[:120]}")
                done += 1
                if progress_every and done % progress_every == 0:
                    suffix = f"/{total}" if total else ""
                    log(label, f"{done}{suffix} done (ok={ok} fail={fail})")
            finally:
                queue.task_done()

    workers = [asyncio.create_task(worker()) for _ in range(concurrency)]
    try:
        for item in items:
            await queue.put(item)
    finally:
        for _ in workers:
            await queue.put(stop)
        await queue.join()
        await asyncio.gather(*workers, return_exceptions=True)
    return ok, fail


async def all_members(guild: discord.Guild) -> list[discord.Member]:
    """Full member list, not the partial cache.

    ``fetch_members`` chunks the gateway request and needs the members
    intent; without it Discord closes with 4014, so fall back to cache.
    """
    try:
        return [member async for member in guild.fetch_members(limit=None)]
    except (discord.Forbidden, discord.HTTPException, discord.ClientException):
        return list(guild.members)


def scope_ids() -> set[str]:
    """The guild ids ``GUILD_IDS`` names, or an empty set for "everything"."""
    return {
        part.strip()
        for part in os.environ.get("GUILD_IDS", "").split(",")
        if part.strip()
    }


def target_guilds(guilds: Iterable[discord.Guild]) -> list[discord.Guild]:
    """The guilds this process was told to touch.

    ``GUILD_IDS`` is how a launcher scopes a module. Empty means every guild the
    token is in, which is what a bare ``python functions/nuke.py`` has always
    done. The panel always sets it, so one click can never escape the server
    that was picked - before this, a module launched from a GUI ran on every
    guild the bot happened to be in.
    """
    wanted = scope_ids()
    if not wanted:
        return list(guilds)
    return [guild for guild in guilds if str(guild.id) in wanted]


def in_scope(guild) -> bool:
    """True when this guild is one the launcher scoped the process to.

    ``target_guilds`` filters the list a module reads once at startup. Event
    handlers never go through that list - a join, a channel created, a member
    arriving all carry their own guild - so a process scoped to one server kept
    working in every server the bot was in. Picking a server in the panel and
    watching a bot get invited somewhere else during the run put the other
    server in the crossfire.
    """
    wanted = scope_ids()
    return not wanted or str(getattr(guild, "id", "")) in wanted


def scope_line(tag: str, guilds: Sequence[discord.Guild]) -> Sequence[discord.Guild]:
    """Log what this process will touch, and say so when it is nothing.

    A bot that is not in the guild the panel picked used to connect, find an
    empty scope and close with no line at all: four bots started, three worked,
    and the console looked like the fourth had simply been skipped.
    """
    if guilds:
        names = ", ".join(guild.name for guild in guilds[:5])
        more = f" (+{len(guilds) - 5} more)" if len(guilds) > 5 else ""
        log(tag, f"{len(guilds)} guild(s) in scope: {names}{more}")
        return guilds
    wanted = os.environ.get("GUILD_IDS", "").strip()
    if wanted:
        log(tag, f"not in {wanted} — nothing to do for this bot")
    else:
        log(tag, "no guilds — nothing to do")
    return guilds


def client_proxy() -> str | None:
    """The egress a gateway client should ride, or None for the direct route.

    The supervisor rotates this per run by exporting NUKECORD_PROXY before it
    spawns a fleet, so a throttled route can be walked around without editing
    the engine. Unset means the same direct connection as always.
    """
    value = os.environ.get("NUKECORD_PROXY", "").strip()
    return value or None


async def refresh_channels(guild: discord.Guild, label: str = "[CORE]") -> None:
    """Pull the channel list from the API before a destructive pass.

    ``guild.channels`` is a gateway cache. A module that starts right after
    another one deleted channels still holds ids that are already gone, so the
    wipe spends attempts on 404s and the flood writes into ghosts. One fetch
    makes every snapshot in the pass real. A failure is logged and ignored: a
    stale list is worse than no refresh, not worse than no run.
    """
    try:
        await guild.fetch_channels()
    except Exception as exc:  # noqa: BLE001 - the pass must still run
        log(label, f"channel refresh failed ({exc}) - using the cached list")


def channel_snapshot(guild: discord.Guild) -> list[discord.abc.GuildChannel]:
    """Every channel plus active threads, de-duplicated by id."""
    channels: list[discord.abc.GuildChannel] = list(guild.channels)
    seen = {channel.id for channel in channels}
    for thread in getattr(guild, "threads", ()):
        if thread.id not in seen:
            channels.append(thread)
            seen.add(thread.id)
    return channels


def undeletable_channel_ids(guild: discord.Guild) -> set[int]:
    """Channels Discord refuses to delete on a community-enabled guild.

    The rules channel and the public-updates channel answer 50074 instead of
    going away, so any wipe that includes them burns a request and a retry for
    nothing. Naming them up front lets a caller skip them and say how many it
    left behind.
    """
    keep: set[int] = set()
    for attribute in ("rules_channel", "public_updates_channel", "system_channel",
                      "afk_channel"):
        channel = getattr(guild, attribute, None)
        if channel is not None:
            keep.add(channel.id)
    return keep


def sendable_text_channels(guild: discord.Guild) -> list[discord.TextChannel]:
    me = guild.me
    out: list[discord.TextChannel] = []
    for channel in guild.channels:
        if not isinstance(channel, discord.TextChannel):
            continue
        if me is not None and not channel.permissions_for(me).send_messages:
            continue
        out.append(channel)
    return out
