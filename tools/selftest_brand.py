"""
selftest_brand.py — offline proofs that keep_branding is honored everywhere.

Every module that touches the guild's own look does a guild PATCH. That PATCH
is the bucket that hands back a 20-minute retry_after, and an operator who set
the branding from the panel does not want a run overwriting it. So each of
those call sites gets a fake guild and a temp config:

    python tools/selftest_brand.py

No network. The guild here is a recorder: `edit()` appends its kwargs and hands
back a tiny object with the fields the read-back grades.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "functions"))

WORK = Path(tempfile.mkdtemp(prefix="nukebrand-"))
CONFIG = WORK / "config.json"


def write_config(**overrides) -> None:
    data = {
        "bots": [{"token": "offline-token", "label": "b1"}],
        "media": [],
        "channel_messages": ["offline test"],
        "server_name": "OFFLINE",
        "channel_count": 1,
        "channel_name": "c",
    }
    data.update(overrides)
    CONFIG.write_text(json.dumps(data, indent=2), encoding="utf-8")


write_config()
os.environ["CONFIG_PATH"] = str(CONFIG)
os.environ["MEDIA_DIR"] = str(WORK / "media")

import discord  # noqa: E402

import core  # noqa: E402
import nuke  # noqa: E402
import omega  # noqa: E402
import purge  # noqa: E402
import settings  # noqa: E402

PASSED = 0
FAILED_CHECKS = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSED, FAILED_CHECKS
    if condition:
        PASSED += 1
        print(f"  ok   {label}")
    else:
        FAILED_CHECKS += 1
        print(f"  FAIL {label}{' - ' + detail if detail else ''}")


class FakeGuild:
    """Records every edit. Read-back fields are what the phases grade."""

    def __init__(self, features=()) -> None:
        self.id = 1
        self.name = "GETFUCKED"
        self.description = "FUCKIG"
        self.features = list(features)
        # Absent read-back fields: every kept pass sends the settings PATCH.
        self.verification_level = None
        self.explicit_content_filter = None
        self.default_notifications = None
        self.edits: list[dict] = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return types.SimpleNamespace(
            description=kwargs.get("description", self.description),
            banner=None,
            splash=None,
        )


def quiet(coro):
    """Run a coroutine, returning (result, stdout)."""

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        result = asyncio.run(coro)
    return result, buf.getvalue()


def test_keep_branding_helper() -> None:
    print("=== the helper reads the config ===")
    write_config()
    check("off by default", settings.keep_branding() is False)
    write_config(keep_branding=True)
    check("true when the file says so", settings.keep_branding() is True)
    write_config(keep_branding="yes")
    check("a truthy string counts", settings.keep_branding() is True)


def test_config_survives_a_bad_file() -> None:
    """The config is a file an operator can open in Notepad.

    Two shapes are valid JSON and still unusable: a document that is not an
    object at all, and a number too large for an int (`1e400` parses to `inf`,
    and `int(inf)` raises OverflowError, not ValueError).
    """
    print("=== a hand-edited config does not stop a module ===")

    raw = CONFIG.read_text(encoding="utf-8")

    for junk in ("[]", "[1, 2, 3]", '"nuke"', "17", "null"):
        CONFIG.write_text(junk, encoding="utf-8")
        try:
            cfg = settings.load_config()
            ok = cfg == {}
        except Exception as exc:  # noqa: BLE001 - the point is that nothing raises
            ok = False
            cfg = f"{type(exc).__name__}: {exc}"
        check(f"a {junk} document reads as an empty config", ok, str(cfg))
        check("and every reader still answers", settings.get_int("channel_count", 5) == 5)

    CONFIG.write_text(raw, encoding="utf-8")

    # `1e400` is how a too-large number arrives from a real file.
    for key, limit in (("messages_per_channel", 100), ("webhook_messages_per_channel", 200)):
        CONFIG.write_text('{"' + key + '": 1e400}', encoding="utf-8")
        reader = settings.get_messages_per_channel if key == "messages_per_channel" else settings.get_webhook_burst
        try:
            value = reader(7)
            ok = 1 <= value <= limit
        except Exception as exc:  # noqa: BLE001
            ok, value = False, f"{type(exc).__name__}: {exc}"
        check(f"{key} of 1e400 falls back to the caller's default", ok, str(value))

    # Infinity inside the omega block too: the block is the first source read.
    CONFIG.write_text('{"omega": {"messages_per_channel": Infinity}}', encoding="utf-8")
    try:
        value = settings.get_messages_per_channel(4)
        ok = value == 4
    except Exception as exc:  # noqa: BLE001
        ok, value = False, f"{type(exc).__name__}: {exc}"
    check("an infinite omega knob is skipped, not raised", ok, str(value))

    # A real number in range must still win over the default.
    write_config()
    CONFIG.write_text('{"omega": {"messages_per_channel": 3}}', encoding="utf-8")
    check("a usable value still wins", settings.get_messages_per_channel(9) == 3)

    # A string number is a number for the clamp, junk is not, zero is clamped up.
    CONFIG.write_text('{"messages_per_channel": "12"}', encoding="utf-8")
    check("a numeric string counts", settings.get_messages_per_channel(1) == 12)
    CONFIG.write_text('{"messages_per_channel": "lots"}', encoding="utf-8")
    check("junk falls back", settings.get_messages_per_channel(6) == 6)
    CONFIG.write_text('{"messages_per_channel": 0}', encoding="utf-8")
    check("zero is clamped to one, not treated as junk", settings.get_messages_per_channel(6) == 1)

    # get_int had a bare `except:` and then clamped the default: a string default
    # raised TypeError outside the guard.
    write_config()
    check("a bad default is still an int", isinstance(settings.get_int("nope", "5"), int))
    check("a numeric default is read, not clamped away", settings.get_int("nope", "5", 1, 250) == 5)
    check("a junk default falls to the floor", settings.get_int("nope", "x", 1, 250) == 1)

    # A token that is a number or an object is a hand-edited mistake. It used to
    # raise AttributeError from `.strip()` inside `TOKEN = get_token()` at
    # import, which stops every module; the string form is at least something a
    # probe can refuse by name.
    for junk in (12345, {"a": 1}, ["x"], True):
        CONFIG.write_text(json.dumps({"token": junk}), encoding="utf-8")
        try:
            got = settings.get_token()
            ok = isinstance(got, str)
        except Exception as exc:  # noqa: BLE001
            ok, got = False, f"{type(exc).__name__}: {exc}"
        check(f"a {type(junk).__name__} token does not raise", ok, str(got)[:40])

    write_config()
    check("a normal config is untouched", settings.get_int("channel_count", 5) == 1)


def test_the_shell_names_the_config_dir() -> None:
    """A packaged install exports NUKECORD_CONF; a hand-run module must read the
    same fleet the panel is looking at, not a legacy guess."""
    print("=== NUKECORD_CONF reaches the module readers ===")
    other = Path(tempfile.mkdtemp(prefix="nukebrand-conf-"))
    (other / "config.json").write_text(json.dumps({"channel_count": 42}), encoding="utf-8")
    previous = os.environ.get("NUKECORD_CONF")
    try:
        os.environ["NUKECORD_CONF"] = str(other)
        named = settings.load_config()
        check("the named directory wins over CONFIG_PATH",
              named.get("channel_count") == 42, str(named.get("channel_count")))
        os.environ["NUKECORD_CONF"] = str(other / "empty")
        fallback = settings.load_config()
        check("a directory with no config falls back",
              fallback.get("channel_count") == 1, str(fallback.get("channel_count")))
    finally:
        if previous is None:
            os.environ.pop("NUKECORD_CONF", None)
        else:
            os.environ["NUKECORD_CONF"] = previous
    check("and the temp fleet is read again", settings.load_config().get("channel_count") == 1)


def test_infinite_knobs() -> None:
    """1e400 is valid JSON and parses to inf; int(inf) is OverflowError.

    Omega builds its budgets at import, so one infinite knob used to stop the
    module before it started, with a traceback about a float. A junk knob reads
    as the documented default instead.
    """
    print("=== an infinite knob does not stop a module ===")
    import media
    write_config(omega={"attach_every": float("inf")})
    check("attach_every reads infinity as off", media.attach_every() == 0,
          str(media.attach_every()))
    saved = omega._OMEGA
    try:
        omega._OMEGA = {"channels": float("inf")}
        check("omega's integer knob falls back", omega._int("channels", 250, 1, 500) == 250,
              str(omega._int("channels", 250, 1, 500)))
        omega._OMEGA = {"channels": "lots"}
        check("a word falls back the same way", omega._int("channels", 250, 1, 500) == 250,
              str(omega._int("channels", 250, 1, 500)))
    finally:
        omega._OMEGA = saved
    write_config()


def test_nuke() -> None:
    print("=== nuke ===")
    write_config(keep_branding=True)
    guild = FakeGuild()
    _, said = quiet(nuke.rebrand(guild))
    check("keep_branding makes no guild edit", not guild.edits, str(guild.edits))
    check("and says why", "branding kept" in said, said.strip()[:120])

    write_config()
    guild = FakeGuild()
    _, said = quiet(nuke.rebrand(guild))
    check("without it the guild is renamed", len(guild.edits) == 1, str(guild.edits))
    check("the name goes out", "name" in (guild.edits[0] if guild.edits else {}),
          str(guild.edits))


def test_purge() -> None:
    print("=== purge ===")
    write_config(keep_branding=True)
    guild = FakeGuild()
    result, said = quiet(purge.rebrand(guild))
    check("purge skips the edit too", not guild.edits, str(guild.edits))
    check("purge reports not-rebranded", result is False, str(result))
    check("purge logs the reason", "branding kept" in said, said.strip()[:120])

    write_config()
    guild = FakeGuild()
    result, _ = quiet(purge.rebrand(guild))
    check("without it purge rebrands", len(guild.edits) == 1 and result is True,
          f"{guild.edits} {result}")


def test_omega() -> None:
    print("=== omega rebrand phase ===")
    write_config(keep_branding=True, omega={"phases": ["rebrand"]})
    guild = FakeGuild()
    report, said = quiet(omega.phase_rebrand(guild))
    check("omega still sends exactly one edit", len(guild.edits) == 1, str(guild.edits))
    sent = guild.edits[0] if guild.edits else {}
    check("no name in the kept edit", "name" not in sent, str(list(sent)))
    check("no description either", "description" not in sent, str(list(sent)))
    check("but the lockdown settings go out",
          "verification_level" in sent and "explicit_content_filter" in sent, str(list(sent)))
    check("the report says kept", report.get("rebranded") == "kept", str(report))
    check("the report grades no gate", report.get("gated") == [], str(report.get("gated")))
    check("omega logs the reason", "branding kept" in said, said.strip()[:120])

    write_config(omega={"phases": ["rebrand"]})
    guild = FakeGuild()
    report, _ = quiet(omega.phase_rebrand(guild))
    sent = guild.edits[0] if guild.edits else {}
    check("without it the name goes out", "name" in sent, str(list(sent)))
    check("and the report is a plain success", report.get("rebranded") is True, str(report))


def test_omega_noop() -> None:
    print("=== a kept pass with nothing to change sends no edit ===")
    write_config(keep_branding=True)
    guild = FakeGuild()
    guild.verification_level = discord.VerificationLevel.none
    guild.explicit_content_filter = discord.ContentFilter.disabled
    guild.default_notifications = discord.NotificationLevel.all_messages
    report, said = quiet(omega.phase_rebrand(guild))
    check("no guild PATCH", not guild.edits, str(guild.edits))
    check("the report says the settings were already there",
          "already at target" in report.get("fields", ""), str(report.get("fields")))
    check("and the log says so too", "already at target" in said, said.strip()[:120])

    # One setting off and the edit has to go out again.
    guild = FakeGuild()
    guild.verification_level = discord.VerificationLevel.none
    guild.explicit_content_filter = discord.ContentFilter.disabled
    guild.default_notifications = discord.NotificationLevel.only_mentions
    report, _ = quiet(omega.phase_rebrand(guild))
    check("a drifted setting sends the edit", len(guild.edits) == 1, str(guild.edits))


def test_create_stops_on_a_closed_bucket() -> None:
    print("=== create phase stops when the bucket is closed ===")
    write_config(keep_branding=True, channel_name="pack-{i}")

    class ClosedBucketGuild(FakeGuild):
        def __init__(self) -> None:
            super().__init__()
            self.create_calls = 0

        async def fetch_channels(self):
            return []

        async def create_text_channel(self, name, topic=None, reason=None):
            self.create_calls += 1
            raise discord.RateLimited(68488.99)

    guild = ClosedBucketGuild()
    # The probe window is a real sleep; a test does not need ten seconds of it.
    saved_probe = core.RATELIMIT_PROBE
    core.RATELIMIT_PROBE = 0.0
    core._PROBE_WINDOW.clear()
    core._PROBE_LEFT.clear()
    try:
        report, said = quiet(omega.phase_create(guild))
    finally:
        core.RATELIMIT_PROBE = saved_probe
        core._PROBE_WINDOW.clear()
        core._PROBE_LEFT.clear()
    budget = omega.CHANNEL_BUDGET
    check("create tried the whole budget", guild.create_calls >= budget,
          f"{guild.create_calls} calls for a budget of {budget}")
    # One round, not two: a closed bucket would answer the next round with the
    # same refusals, so every extra call is a request spent on a known no. The
    # allowance above the budget is the probe retries, which are bounded.
    ceiling = budget * (core.PROBE_TRIES + 1)
    check("create stopped after one round", guild.create_calls < ceiling,
          f"{guild.create_calls} calls, ceiling {ceiling}")
    check("it says the bucket is closed", "bucket is closed" in said, said.strip()[-160:])
    check("nothing is reported as created", report.get("created") == 0, str(report))


def test_community_floor() -> None:
    print("=== community guild keeps its floor ===")
    write_config(keep_branding=True)
    guild = FakeGuild(features=["COMMUNITY"])
    quiet(omega.phase_rebrand(guild))
    sent = guild.edits[0] if guild.edits else {}
    check("verification stays at medium", getattr(sent.get("verification_level"), "name", "") == "medium",
          str(sent.get("verification_level")))
    check("filter stays at all members", getattr(sent.get("explicit_content_filter"), "name", "") == "all_members",
          str(sent.get("explicit_content_filter")))


def main() -> int:
    test_keep_branding_helper()
    test_config_survives_a_bad_file()
    test_the_shell_names_the_config_dir()
    test_infinite_knobs()
    test_nuke()
    test_purge()
    test_omega()
    test_omega_noop()
    test_create_stops_on_a_closed_bucket()
    test_community_floor()
    print()
    print(f"{PASSED} passed, {FAILED_CHECKS} failed")
    return 0 if FAILED_CHECKS == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
