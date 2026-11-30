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
