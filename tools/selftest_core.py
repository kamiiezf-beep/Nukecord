"""
selftest_core.py — offline assertions for the shared runtime.

No network, no tokens, no guild: every check here is about the parts of
`functions/core.py` that decide *how fast* and *how safely* the modules fan
out. Those are the parts a live run cannot isolate — a bad governor still
sends messages, it just sends them slowly — so they get their own harness.

    python tools/selftest_core.py

Exit code 0 means every assertion held. Any failure prints the label and the
expectation that broke, and the process exits 1 so a build script can gate on it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import re
import subprocess
import sys
import time
import types
from pathlib import Path

import discord

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "functions"))

import core  # noqa: E402
from core import (  # noqa: E402
    FAILED,
    Governor,
    Throughput,
    bounded_map,
    call,
    channel_snapshot,
    pick,
    render,
    sendable_text_channels,
    undeletable_channel_ids,
)

PASSED = 0
FAILED_CHECKS = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSED, FAILED_CHECKS
    if condition:
        PASSED += 1
        print(f"  ok   {label}")
    else:
        FAILED_CHECKS += 1
        print(f"  FAIL {label}{(' — ' + detail) if detail else ''}")


def _http(status: int, retry_after: float | None = None):
    """Build a discord HTTPException with just enough response to be read."""

    class Response:
        status = 0
        reason = ""

        def __init__(self, code: int) -> None:
            self.status = code
            self.reason = str(code)
            self.headers = {}

    response = Response(status)
    if retry_after is not None:
        response.headers = {"Retry-After": str(retry_after)}
    import discord

    if status == 429:
        exc = discord.HTTPException(response, "rate limited")
        exc.status = 429
        return exc
    if status == 403:
        return discord.Forbidden(response, "forbidden")
    if status == 404:
        return discord.NotFound(response, "not found")
    exc = discord.HTTPException(response, f"http {status}")
    exc.status = status
    return exc


# ---------------------------------------------------------------- pure helpers
def test_helpers() -> None:
    check("render {i}", render("nuke-{i}", 7) == "nuke-7")
    check("render {n}", render("nuke-{n}", 7) == "nuke-8")
    check("render {rand} is digits", render("{rand}", 0).isdigit())
    check("render empty template", render("", 3) == "")
    check("render {date} is a date", re.fullmatch(r"\d{4}-\d{2}-\d{2}", render("{date}")) is not None,
          render("{date}"))
    check("render {time} is a clock", re.fullmatch(r"\d{2}:\d{2}:\d{2}", render("{time}")) is not None,
          render("{time}"))
    check("render {unix} is seconds", render("{unix}").isdigit() and len(render("{unix}")) == 10,
          render("{unix}"))
    check("a message mixes index and clock",
          re.fullmatch(r"nuked 5 at \d{2}:\d{2}:\d{2}", render("nuked {i} at {time}", 5)) is not None,
          render("nuked {i} at {time}", 5))
    check("pick from pool", pick(["a"]) == "a")
    check("pick fallback", pick([], "x") == "x")


def test_env_ceiling() -> None:
    """`NUKE_RPS` is typed by hand and core is imported by every module."""
    print("=== NUKE_RPS survives a bad value ===")

    saved = os.environ.get("NUKE_RPS")

    def read(value):
        os.environ["NUKE_RPS"] = value
        return core._env_ceiling("NUKE_RPS", 48)

    try:
        check("a real number is used", read("24") == 24)
        check("above the ceiling is capped", read("900") == 48)
        check("below the floor is raised", read("1") == 2)
        check("a word reads as the default", read("fast") == 48)
        check("an empty value reads as the default", read("") == 48)
        check("a float reads as the default", read("12.5") == 48)
        check("an infinite value reads as the default", read("inf") == 48)
        check("a huge number is capped, not raised", read("9" * 40) == 48)
    finally:
        if saved is None:
            os.environ.pop("NUKE_RPS", None)
        else:
            os.environ["NUKE_RPS"] = saved

    # The import is the thing that broke: run the module in a child with junk in
    # the environment rather than reloading it into this process.
    done = subprocess.run(
        [sys.executable, "-c", "import core; print(core.GOVERNOR.rps)"],
        cwd=str(ROOT / "functions"),
        env={**os.environ, "NUKE_RPS": "fast", "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    check(
        "core imports with NUKE_RPS=fast",
        done.returncode == 0 and done.stdout.strip().startswith("48"),
        (done.stderr or "").strip()[-200:],
    )

    # Every knob below is documented and typed by hand. One child, junk in all
    # of them, asserting the modules imported and fell back to the defaults.
    junk = {
        "NUKE_RPS": "fast",
        "NUKE_PROBE": "soon",
        "SN_CHANNELS": "lots",
        "SN_SECONDS": "",
        "SN_CONCURRENCY": "many",
        "SN_FLOOD_CONCURRENCY": "wide",
        "BOT_COUNT": "x",
        "BOT_INDEX": "first",
    }
    code = (
        "import super_nuke as s, omega as o, core as c;"
        "print(c.RATELIMIT_PROBE, s.TOTAL_CHANNELS, s.SECONDS, s.BOT_COUNT,"
        " s.CONCURRENCY, s.FLOOD_CONCURRENCY, o.BOT_COUNT, o.BOT_INDEX)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT / "functions"),
        env={**os.environ, **junk, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    got = done.stdout.strip()
    check(
        "super_nuke and omega import with every SN_*/BOT_* knob junk",
        done.returncode == 0 and got == "10.0 250 0 5 16 64 1 0",
        f"exit {done.returncode} out={got!r} err={(done.stderr or '').strip()[-160:]}",
    )

    # The helpers themselves, in this process.
    saved = {key: os.environ.get(key) for key in ("PROBE_A", "PROBE_B")}
    try:
        os.environ["PROBE_A"] = "24"
        check("env_int reads a real number", core.env_int("PROBE_A", 1) == 24)
        check("env_int clamps low", core.env_int("PROBE_A", 1, 30) == 30)
        check("env_int clamps high", core.env_int("PROBE_A", 1, None, 20) == 20)
        os.environ["PROBE_A"] = "x" * 400
        check("env_int reads junk as the default", core.env_int("PROBE_A", 7) == 7)
        os.environ["PROBE_B"] = "inf"
        check("env_int reads inf as the default", core.env_int("PROBE_B", 9, 1, 48) == 9)
        check("env_float reads a real number", core.env_float("PROBE_A", 1.5) == 1.5)
        os.environ["PROBE_B"] = "soon"
        check("env_float reads junk as the default", core.env_float("PROBE_B", 2.5) == 2.5)
        os.environ["PROBE_B"] = "-4"
        check("env_float floors at its minimum", core.env_float("PROBE_B", 2.5, 0.0) == 0.0)
        check("an unset knob reads as the default", core.env_int("PROBE_NEVER_SET", 3) == 3)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        for key in ("PROBE_A", "PROBE_B"):
            os.environ.pop(key, None)


# ------------------------------------------------------------------- governor
async def test_governor() -> None:
    gov = Governor(48)
    check("governor clamps above 48", gov._base == 48.0)
    check("governor clamps below 2", Governor(0)._base == 2.0)

    # A full bucket must hand out its reserve without sleeping, then start
    # spacing. If the burst path regressed, the first acquire would block.
    loop = asyncio.get_running_loop()
    started = loop.time()
    for _ in range(int(gov._base)):
        await gov.acquire()
    burst = loop.time() - started
    check("governor bursts the reserve", burst < 0.25, f"took {burst:.3f}s")

    started = loop.time()
    await gov.acquire()
    spaced = loop.time() - started
    check("governor paces after the reserve", spaced >= 0.005, f"took {spaced:.4f}s")

    # One penalty window must cost exactly one rate cut, no matter how many
    # coroutines report the same 429.
    fresh = Governor(48)
    before = fresh.rps
    fresh.penalize(2.0)
    once = fresh.rps
    fresh.penalize(2.0)
    twice = fresh.rps
    check("penalty cuts the rate", once < before, f"{before} -> {once}")
    check("second hit in the window is free", twice == once, f"{once} -> {twice}")
    check("penalty floor holds", once >= 6.0, str(once))
    check("penalty counts every hit", fresh.penalties == 2, str(fresh.penalties))

    fresh._recover_step()
    check("recover raises the rate", fresh.rps > twice, f"{twice} -> {fresh.rps}")
    for _ in range(50):
        fresh.reward()
    check("reward never exceeds base", fresh.rps <= fresh._base, str(fresh.rps))

    # The bucket must actually be dry after a penalty, not just slower.
    dry = Governor(48)
    dry.penalize(0.5)
    check("penalty empties the bucket", dry._tokens == 0.0, str(dry._tokens))

    # Discord hands out retry_after values in the hundreds of seconds; honouring
    # one literally parks every phase behind a single channel operation.
    capped = Governor(48)
    loop = asyncio.get_running_loop()
    capped.penalize(600.0)
    window = capped._penalty_until - loop.time()
    check("penalty window is capped", window <= 46.0, f"{window:.1f}s")

    # retry_after arrives as JSON, so it can be anything the response said.
    # "NaN" and "later" both used to reach float() on the fallback line, which
    # sat outside the guard that protected the header.
    weird = Governor(48)
    weird.penalize(float("nan"))
    window = weird._penalty_until - loop.time()
    check("a NaN window floors instead of poisoning the bucket", window <= 1.1, f"{window:.2f}s")

    hostile = _http(429)
    hostile.retry_after = "later"
    check("a junk retry_after backs off instead of raising",
          core._retry_after(hostile) == 2.0, str(core._retry_after(hostile)))
    hostile.retry_after = float("inf")
    check("an infinite retry_after is capped",
          core._retry_after(hostile) == 300.0, str(core._retry_after(hostile)))
    hostile.retry_after = "4.5"
    check("a numeric string is honoured",
          core._retry_after(hostile) == 4.5, str(core._retry_after(hostile)))
    header_only = _http(429, retry_after=float("inf"))
    check("an infinite header is capped too",
          core._retry_after(header_only) == 300.0, str(core._retry_after(header_only)))

    # The gateway's RateLimited carries the same untyped value, and the wait was
    # read with a bare float() inside the handler — a junk value raised out of
    # the retry loop instead of backing off.
    import discord as _discord

    gateway = _discord.RateLimited(retry_after=1.0)
    gateway.retry_after = "later"
    check("a gateway RateLimited with junk backs off",
          core._retry_after(gateway) == 2.0, str(core._retry_after(gateway)))


# ----------------------------------------------------------------- throughput
async def test_throughput() -> None:
    meter = Throughput(window=0.5)
    for _ in range(5):
        meter.record("ping")
        await asyncio.sleep(0.02)
    check("throughput counts", meter.total["ping"] == 5)
    check("throughput rate is positive", meter.rate("ping") > 0, str(meter.rate("ping")))
    check("throughput ignores unknown kinds in rate", meter.rate("req") == 0.0)
    meter.record("ping", 0)
    check("throughput ignores n<=0", meter.total["ping"] == 5)
    snap = meter.snapshot()
    check("snapshot carries ping_total", snap["ping_total"] == 5.0)


# ---------------------------------------------------------------- bounded_map
async def test_bounded_map() -> None:
    live = {"now": 0, "max": 0}

    async def work(item: int) -> bool:
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        await asyncio.sleep(0.01)
        live["now"] -= 1
        return item % 5 != 0

    ok, failed = await bounded_map(work, list(range(40)), concurrency=4, progress_every=0)
    check("bounded_map caps concurrency", live["max"] <= 4, str(live["max"]))
    check("bounded_map counts successes", ok == 32, str(ok))
    check("bounded_map counts failures", failed == 8, str(failed))

    async def boom(item: int) -> bool:
        if item == 3:
            raise RuntimeError("boom")
        return True

    ok, failed = await bounded_map(boom, list(range(5)), concurrency=2, progress_every=0)
    check("bounded_map survives an exception", failed == 1, str(failed))
    check("bounded_map keeps the rest", ok == 4, str(ok))

    ok, failed = await bounded_map(work, [], concurrency=4, progress_every=0)
    check("bounded_map handles empty input", (ok, failed) == (0, 0))


# ----------------------------------------------------------------------- call
async def test_call() -> None:
    calls = {"n": 0}

    async def forbidden() -> None:
        calls["n"] += 1
        raise _http(403)

    result = await call(forbidden)
    check("call treats Forbidden as terminal", result is FAILED)
    check("call does not retry Forbidden", calls["n"] == 1, str(calls["n"]))

    calls["n"] = 0

    async def notfound() -> None:
        calls["n"] += 1
        raise _http(404)

    check("call treats NotFound as terminal", await call(notfound) is FAILED)
    check("call does not retry NotFound", calls["n"] == 1, str(calls["n"]))

    # Deleting a channel takes its threads with it, so the thread deletes then
    # answer 404 for something that is already gone - the goal state, not a
    # failure. gone_ok says so; a refusal is still a refusal.
    calls["n"] = 0

    async def already_gone() -> None:
        calls["n"] += 1
        raise _http(404)

    check("gone_ok turns a 404 into GONE", await call(already_gone, gone_ok=True) is core.GONE)
    check("gone_ok does not retry either", calls["n"] == 1, str(calls["n"]))
    check("GONE is truthy", bool(core.GONE) is True)

    async def refused_gone_ok() -> None:
        raise _http(403)

    check("gone_ok does not forgive a Forbidden",
          await call(refused_gone_ok, gone_ok=True) is FAILED)

    async def work(item: int) -> None:
        raise _http(404)

    ok, failed = await bounded_map(
        lambda item: call(lambda: work(item), gone_ok=True), [1, 2, 3], concurrency=2, progress_every=0
    )
    check("a wipe counts an absent channel as done", (ok, failed) == (3, 0), f"{ok}/{failed}")

    # A silent FAILED leaves the panel saying "1 failed" with no reason. The
    # first few terminal refusals per label speak, the rest stay quiet so a run
    # that hits 400 closed DMs does not print 400 lines.
    async def refused() -> None:
        raise _http(403)

    core._TERMINAL_WHY.clear()
    first = io.StringIO()
    with contextlib.redirect_stdout(first):
        await call(refused, label="[TEST]")
    said = first.getvalue()
    check("a labelled Forbidden says why it failed", "refused:" in said, said.strip()[:120])
    quiet = io.StringIO()
    with contextlib.redirect_stdout(quiet):
        for _ in range(core._TERMINAL_LIMIT + 2):
            await call(refused, label="[TEST]")
    repeats = [line for line in quiet.getvalue().splitlines() if line.strip()]
    check("the same refusal stops printing after the limit",
          len(repeats) == core._TERMINAL_LIMIT - 1, f"{len(repeats)} line(s): {repeats[:2]}")
    core._TERMINAL_WHY.clear()

    attempts = {"n": 0}

    async def flaky_500() -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise _http(500)
        return "done"

    check("call retries 5xx", await call(flaky_500) == "done")
    check("call used three attempts", attempts["n"] == 3, str(attempts["n"]))

    attempts["n"] = 0
    penalties_before = core.GOVERNOR.penalties

    async def flaky_429() -> str:
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise _http(429, retry_after=0.1)
        return "ok"

    check("call retries 429", await call(flaky_429) == "ok")
    check(
        "call feeds the governor on 429",
        core.GOVERNOR.penalties > penalties_before,
        str(core.GOVERNOR.penalties),
    )

    async def always_500() -> None:
        raise _http(500)

    check("call gives up after attempts", await call(always_500, attempts=2) is FAILED)

    # A guild PATCH after repeated renames hands back a retry_after in the
    # thousands of seconds. discord.py would sleep it out inside the call and a
    # whole nuke sat frozen for 22 minutes. Past the ceiling the call is probed
    # a bounded number of times and then written off — Discord advertises
    # retry_after=86400 on channel create while the route reopens in under a
    # second, so refusing on the first long number throws away work that would
    # have landed.
    # A zero probe window keeps the attempt count deterministic. With a real
    # window, `asyncio.sleep` on Windows returns on the 15.6ms timer tick, so a
    # 20ms sleep can come back before its own deadline and the next attempt
    # takes the sibling path instead of spending a probe — three attempts on one
    # machine, four on another. The window itself is exercised below.
    saved_probe = core.RATELIMIT_PROBE
    core.RATELIMIT_PROBE = 0.0
    try:
        core._PROBE_WINDOW.clear()
        core._PROBE_LEFT.clear()
        long_wait = {"n": 0}

        async def long_bucket() -> None:
            long_wait["n"] += 1
            raise discord.RateLimited(core.RATELIMIT_WAIT + 600)

        said = io.StringIO()
        started = time.perf_counter()
        with contextlib.redirect_stdout(said):
            result = await call(long_bucket, label="[TEST-LONG]")
        took = time.perf_counter() - started
        check("a bucket longer than the ceiling is refused", result is FAILED)
        check("a long bucket is probed before it is refused",
              long_wait["n"] == core.PROBE_TRIES + 1, str(long_wait["n"]))
        check("the probes are bounded", took < 2.0, f"{took:.2f}s")
        check("the refusal names the probes", "probes" in said.getvalue(),
              said.getvalue().strip()[:120])
        # A phase reads this counter to tell "nothing to create" from "the bucket
        # is closed", so it has to move on every abandoned call.
        check("the give-up is counted", core.giveups() >= 1, str(core.giveups()))

        core._PROBE_WINDOW.clear()
        core._PROBE_LEFT.clear()
        header_429 = {"n": 0}

        async def long_header_429() -> None:
            header_429["n"] += 1
            raise _http(429, retry_after=core.RATELIMIT_WAIT + 30)

        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            result = await call(long_header_429, label="[TEST-HDR]")
        check("a 429 header past the ceiling is refused too", result is FAILED)
        check("it is probed the same way",
              header_429["n"] == core.PROBE_TRIES + 1, str(header_429["n"]))

        # The bug that built one channel out of 250: the first worker got a
        # probe, every sibling that landed in the same window was handed a
        # silent failure. A shared window means they all wait it out and retry.
        core._PROBE_WINDOW.clear()
        core._PROBE_LEFT.clear()
        core.RATELIMIT_PROBE = 0.05

        async def once_then_ok() -> str:
            seen = {"n": 0}

            async def body() -> str:
                seen["n"] += 1
                if seen["n"] == 1:
                    raise discord.RateLimited(core.RATELIMIT_WAIT + 600)
                return "ok"

            return await call(body, label="[TEST-SHARED]")

        quiet = io.StringIO()
        started = time.perf_counter()
        with contextlib.redirect_stdout(quiet):
            results = await asyncio.gather(*(once_then_ok() for _ in range(6)))
        shared_took = time.perf_counter() - started
        check("every worker in a shared window retries and lands",
              results == ["ok"] * 6, str(results))
        check("the window is opened once for all of them", "probing" in quiet.getvalue()
              and quiet.getvalue().count("probing") == 1,
              f"{quiet.getvalue().count('probing')} probe line(s)")
        check("six workers wait one window, not six",
              shared_took < 0.25, f"{shared_took:.3f}s for 6 workers")

        # A call that gets through refunds the label, so a long healthy run is
        # never left without a probe for the one refusal that matters.
        async def fine() -> str:
            return "fine"

        core._PROBE_LEFT["[TEST-SHARED]"] = 0
        core._PROBE_WINDOW["[TEST-SHARED]"] = 0.0
        with contextlib.redirect_stdout(io.StringIO()):
            await call(fine, label="[TEST-SHARED]")
        check("a success refunds the label's probes",
              "[TEST-SHARED]" not in core._PROBE_LEFT, str(core._PROBE_LEFT))
    finally:
        core.RATELIMIT_PROBE = saved_probe
        core._PROBE_WINDOW.clear()
        core._PROBE_LEFT.clear()

    async def fresh_coroutine() -> str:
        return "fresh"

    # The historical bug: retrying the same coroutine object raised
    # "cannot reuse already awaited coroutine". call() takes a factory, so this
    # must be safe even when the body fails first.
    made = {"n": 0}

    def factory():
        made["n"] += 1
        return fresh_coroutine()

    check("call accepts a factory", await call(factory) == "fresh")
    check("call built one coroutine", made["n"] == 1, str(made["n"]))


# ------------------------------------------------------------ guild snapshots
class FakeChannel:
    def __init__(self, cid: int, kind: str, permissions=True) -> None:
        self.id = cid
        self.kind = kind
        self._permissions = permissions
        self.guild = None

    def permissions_for(self, member) -> types.SimpleNamespace:
        return types.SimpleNamespace(send_messages=self._permissions)


class FakeText(FakeChannel):
    """Stands in for discord.TextChannel inside sendable_text_channels."""


class FakeVoice(FakeChannel):
    """Stands in for discord.VoiceChannel — must be filtered out."""


class FakeGuild:
    def __init__(self) -> None:
        self.id = 1
        self.text = FakeText(10, "text")
        self.voice = FakeVoice(11, "voice")
        self.thread = FakeText(12, "thread")
        self.readonly = FakeText(13, "text", permissions=False)
        for channel in (self.text, self.voice, self.thread, self.readonly):
            channel.guild = self
        # The thread appears in both lists on purpose: the snapshot has to
        # de-duplicate, or a flood would double-post into every active thread.
        self.channels = [self.text, self.voice, self.thread, self.readonly]
        self.threads = [self.thread]
        self.me = object()


async def test_snapshots() -> None:
    guild = FakeGuild()
    snapshot = channel_snapshot(guild)
    ids = [channel.id for channel in snapshot]
    check("snapshot includes text", 10 in ids)
    check("snapshot includes voice", 11 in ids)
    check("snapshot includes threads", 12 in ids)
    check("snapshot de-duplicates", len(ids) == len(set(ids)), str(ids))
    check("snapshot covers every channel", len(ids) == 4, str(ids))

    # sendable_text_channels asks `isinstance(channel, discord.TextChannel)`, so
    # swap the module's discord reference for the duration of the check rather
    # than trying to forge a real TextChannel instance.
    real_discord = core.discord
    core.discord = types.SimpleNamespace(TextChannel=FakeText)
    try:
        sendable = sendable_text_channels(guild)
    finally:
        core.discord = real_discord
    sendable_ids = [channel.id for channel in sendable]
    check("sendable keeps writable text", 10 in sendable_ids, str(sendable_ids))
    check("sendable drops read-only", 13 not in sendable_ids, str(sendable_ids))
    check("sendable drops voice", 11 not in sendable_ids, str(sendable_ids))

    # A community guild cannot delete its rules or public-updates channel, and
    # says so with a 400 that no retry clears. Those ids have to be known before
    # a wipe starts, not discovered by failing.
    guild.rules_channel = FakeText(20, "text")
    guild.public_updates_channel = FakeText(21, "text")
    guild.system_channel = None
    guild.afk_channel = None
    keep = undeletable_channel_ids(guild)
    check("required channels are named", keep == {20, 21}, str(sorted(keep)))
    guild.rules_channel = None
    guild.public_updates_channel = None
    check("an ordinary guild keeps nothing", undeletable_channel_ids(guild) == set(),
          str(sorted(undeletable_channel_ids(guild))))


def test_no_raw_template_reaches_send() -> None:
    """A pool template must be rendered before it is sent.

    Twice now a module shipped a `{i}` to Discord untouched: the expander exists
    in core, but a send path used the template variable directly. Rendering is
    cheap and the failure is visible to everyone in the channel, so the sources
    are checked for the shapes that got it wrong rather than trusting review.
    """
    root = Path(__file__).resolve().parent.parent / "functions"
    offenders = []
    for source in sorted(root.glob("*.py")):
        body = source.read_text(encoding="utf-8")
        for number, line in enumerate(body.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # `send(message` / `content=pick(` / `send(pick(` ship the raw
            # template. `send(body` and `send(render(...))` are already expanded.
            if re.search(r"\.send\(\s*message\b", line) and "render(" not in line:
                offenders.append(f"{source.name}:{number} {stripped[:70]}")
            if re.search(r"content=\s*pick\(", line):
                offenders.append(f"{source.name}:{number} {stripped[:70]}")
    check("no module sends a raw template", not offenders, "; ".join(offenders))


# ------------------------------------------------------- ratelimit cache patch
async def test_ratelimit_cache() -> None:
    """discord.py must not shut itself out of a bucket that still has tokens.

    Measured on a live create response after a mass wipe (2026-11-29):

        x-ratelimit-limit: 2000
        x-ratelimit-remaining: 1550
        x-ratelimit-reset-after: 80279.861

    Fifteen hundred and fifty tokens in the bucket, and ``Ratelimit.acquire``
    raised ``RateLimited(80279)`` anyway — it compares the window length against
    ``max_ratelimit_timeout`` before it looks at ``remaining``. That is what made
    a 250-channel pass build one channel.
    """
    from discord.http import Ratelimit

    class Response:
        def __init__(self, headers: dict) -> None:
            self.headers = headers

    live = Ratelimit(60)
    live.update(Response({
        "X-Ratelimit-Limit": "2000",
        "X-Ratelimit-Remaining": "1550",
        "X-Ratelimit-Reset-After": "80279.861",
    }))
    check("a live bucket keeps its token count", live.remaining == 1550, str(live.remaining))
    check("an absurd window is capped while tokens remain",
          live.reset_after <= 60.0, f"{live.reset_after:.1f}s")
    check("a capped bucket does not advertise a 22-hour block",
          live.expires - asyncio.get_running_loop().time() <= 61.0)

    empty = Ratelimit(60)
    empty.update(Response({
        "X-Ratelimit-Limit": "2000",
        "X-Ratelimit-Remaining": "0",
        "X-Ratelimit-Reset-After": "80279.861",
    }))
    check("an empty bucket keeps its real window",
          empty.reset_after > 60.0, f"{empty.reset_after:.1f}s")

    # The patch must survive a second import and stay a single wrapper.
    core._patch_ratelimit_expiry()
    check("the patch installs once", getattr(Ratelimit, "_nukecord_patched", False) is True)


# ------------------------------------------------------------------ scope line
async def test_scope_line() -> None:
    """A bot outside the picked guild must say so instead of closing silently."""

    class Guild:
        def __init__(self, gid: int, name: str) -> None:
            self.id = gid
            self.name = name

    guilds = [Guild(1, "alpha"), Guild(2, "beta")]
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        kept = core.scope_line("[TEST]", guilds)
    check("scope_line passes the guilds through", kept == guilds)
    check("scope_line names what it will touch", "2 guild(s) in scope: alpha, beta" in said.getvalue(),
          said.getvalue().strip()[:120])

    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        kept = core.scope_line("[TEST]", [])
    check("an empty scope stays empty", kept == [])
    check("an empty scope is never silent", "nothing to do" in said.getvalue(),
          said.getvalue().strip()[:120])

    saved = core.os.environ.pop("GUILD_IDS", None)
    try:
        core.os.environ["GUILD_IDS"] = "999"
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            core.scope_line("[TEST]", [])
        check("a bot outside the picked guild says which one",
              "not in 999" in said.getvalue(), said.getvalue().strip()[:120])
    finally:
        core.os.environ.pop("GUILD_IDS", None)
        if saved is not None:
            core.os.environ["GUILD_IDS"] = saved


# ------------------------------------------------------------- scope guards
def test_scope_guards() -> None:
    """Every event handler has to ask whether its guild is in scope.

    ``target_guilds`` filters the list a module reads once at startup. A join,
    a channel created, a member arriving - none of those go through that list;
    each carries its own guild. Before in_scope() a process scoped to one server
    kept working in every server the bot was in, so a bot invited somewhere else
    mid-run took the other server with it.
    """

    class Guild:
        def __init__(self, gid: int) -> None:
            self.id = gid

    saved = core.os.environ.get("GUILD_IDS")
    try:
        core.os.environ.pop("GUILD_IDS", None)
        check("no GUILD_IDS is every guild", core.in_scope(Guild(1)) is True)
        core.os.environ["GUILD_IDS"] = "1, 2"
        check("a named guild is in scope", core.in_scope(Guild(2)) is True)
        check("another guild is not", core.in_scope(Guild(3)) is False)
        check("an object with no id is not in scope", core.in_scope(object()) is False)
        check("scope_ids strips the spaces", core.scope_ids() == {"1", "2"},
              str(core.scope_ids()))
        check("target_guilds reads the same set",
              [g.id for g in core.target_guilds([Guild(1), Guild(3)])] == [1],
              str([g.id for g in core.target_guilds([Guild(1), Guild(3)])]))
    finally:
        core.os.environ.pop("GUILD_IDS", None)
        if saved is not None:
            core.os.environ["GUILD_IDS"] = saved

    # The AST audit: a handler added later without a guard fails here instead of
    # in someone else's server. on_ready is exempt because it builds its list
    # through target_guilds().
    import ast

    unguarded: list[str] = []
    for path in sorted((ROOT / "functions").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            is_event = any(
                isinstance(item, ast.Attribute) and item.attr == "event"
                for item in node.decorator_list
            )
            if not is_event or node.name == "on_ready":
                continue
            calls = {
                sub.func.id
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
            }
            if not calls & {"in_scope", "_targeted"}:
                unguarded.append(f"{path.name}:{node.name}")
    check("every guild event handler checks its scope", not unguarded, ", ".join(unguarded))


# ---------------------------------------------------------------- give-up line
async def test_report_giveups() -> None:
    """A run that lost calls must not print a bare 'complete'."""
    saved = core._GAVE_UP[0]
    try:
        core._GAVE_UP[0] = 0
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            core.report_giveups("[TEST]")
        check("a clean run says nothing extra", said.getvalue() == "", said.getvalue()[:120])

        core._GAVE_UP[0] = 7
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            counted = core.report_giveups("[TEST]")
        check("a lossy run reports the count", counted == 7, str(counted))
        check("the loss line names the count", "7 call(s) abandoned" in said.getvalue(),
              said.getvalue().strip()[:120])
    finally:
        core._GAVE_UP[0] = saved


async def main() -> int:
    print("core selftest")
    test_helpers()
    test_env_ceiling()
    test_no_raw_template_reaches_send()
    await test_governor()
    await test_throughput()
    await test_bounded_map()
    await test_call()
    await test_ratelimit_cache()
    await test_scope_line()
    test_scope_guards()
    await test_report_giveups()
    await test_snapshots()
    print(f"\n{PASSED} passed, {FAILED_CHECKS} failed")
    return 0 if FAILED_CHECKS == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
