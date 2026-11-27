"""
selftest_core.py â€” offline assertions for the shared runtime.

No network, no tokens, no guild: every check here is about the parts of
`functions/core.py` that decide *how fast* and *how safely* the modules fan
out. Those are the parts a live run cannot isolate â€” a bad governor still
sends messages, it just sends them slowly â€” so they get their own harness.

    python tools/selftest_core.py

Exit code 0 means every assertion held. Any failure prints the label and the
expectation that broke, and the process exits 1 so a build script can gate on it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import re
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
        print(f"  FAIL {label}{(' â€” ' + detail) if detail else ''}")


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
    # whole nuke sat frozen for 22 minutes. Past the ceiling, call() gives up
    # immediately and names the wait.
    long_wait = {"n": 0}

    async def long_bucket() -> None:
        long_wait["n"] += 1
        raise discord.RateLimited(core.RATELIMIT_WAIT + 600)

    said = io.StringIO()
    started = time.perf_counter()
    with contextlib.redirect_stdout(said):
        result = await call(long_bucket, label="[TEST]")
    took = time.perf_counter() - started
    check("a bucket longer than the ceiling is refused", result is FAILED)
    check("a long bucket is not retried", long_wait["n"] == 1, str(long_wait["n"]))
    check("the refusal is immediate", took < 2.0, f"{took:.2f}s")
    check("the refusal names the wait", "gave up on this call" in said.getvalue(),
          said.getvalue().strip()[:120])
    # A phase reads this counter to tell "nothing to create" from "the bucket is
    # closed", so it has to move on every abandoned call.
    check("the give-up is counted", core.giveups() >= 1, str(core.giveups()))

    header_429 = {"n": 0}

    async def long_header_429() -> None:
        header_429["n"] += 1
        raise _http(429, retry_after=core.RATELIMIT_WAIT + 30)

    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        result = await call(long_header_429, label="[TEST]")
    check("a 429 header past the ceiling is refused too", result is FAILED)
    check("it is not retried either", header_429["n"] == 1, str(header_429["n"]))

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
    """Stands in for discord.VoiceChannel â€” must be filtered out."""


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


async def main() -> int:
    print("core selftest")
    test_helpers()
    test_no_raw_template_reaches_send()
    await test_governor()
    await test_throughput()
    await test_bounded_map()
    await test_call()
    await test_snapshots()
    print(f"\n{PASSED} passed, {FAILED_CHECKS} failed")
    return 0 if FAILED_CHECKS == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
