"""
selftest_chaos.py — offline assertions for the god-role grant.

The live run that found the bug: Chaos Mode created the role, then granted it to
four bot accounts and skipped the one human in the guild. The grant walked
``guild.members``, which on a fresh connection holds whatever the gateway has
sent so far, and it never filtered bots at all. Every member that is not the
calling bot got an all-permissions role, which in a fleet guild means the fleet
promotes itself.

    python tools/selftest_chaos.py

Exit code 0 means every assertion held.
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

WORK = Path(tempfile.mkdtemp(prefix="nukecord-chaos-"))
CONFIG = WORK / "config.json"
CONFIG.write_text(
    json.dumps(
        {
            "bots": [{"name": "probe", "token": "Bot." + "x" * 40}],
            "speed_preset": "max",
            "channel_count": 2,
        },
        indent=2,
    ),
    encoding="utf-8",
)
os.environ["CONFIG_PATH"] = str(CONFIG)

import discord  # noqa: E402

import chaos  # noqa: E402

PASSED = 0
FAILED_CHECKS = 0

SELF_ID = 999_000_000_000_000_001


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSED, FAILED_CHECKS
    if condition:
        PASSED += 1
        print(f"  ok   {label}")
    else:
        FAILED_CHECKS += 1
        print(f"  FAIL {label}" + (f" — {detail}" if detail else ""))


def quiet(coro):
    """Run a coroutine with stdout captured; return (result, text)."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        result = asyncio.run(coro)
    return result, buffer.getvalue()


class FakePermissions:
    def __init__(self, manage_roles: bool = True, administrator: bool = False) -> None:
        self.manage_roles = manage_roles
        self.administrator = administrator


class FakeRole:
    def __init__(self, name: str, position: int = 1, *, managed: bool = False,
                 administrator: bool = False, permissions=None) -> None:
        self.name = name
        self.position = position
        self.managed = managed
        self.permissions = permissions or FakePermissions(administrator=administrator)
        self.edits: list[dict] = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        if "position" in kwargs:
            self.position = kwargs["position"]
        return self


class FakeMember:
    def __init__(self, mid: int, name: str, *, bot: bool = False) -> None:
        self.id = mid
        self.name = name
        self.bot = bot
        self.roles: list[FakeRole] = []

    async def add_roles(self, role, reason=None):
        self.roles.append(role)
        return None


class FakeGuild:
    def __init__(self, members: list[FakeMember], *, fetch_raises: bool = False) -> None:
        self.id = 4242
        self.name = "range"
        self.members = list(members)
        self.roles = [FakeRole("@everyone", 0)]
        self.me = types.SimpleNamespace(
            guild_permissions=FakePermissions(),
            top_role=FakeRole("bot", 5),
        )
        self.fetch_raises = fetch_raises
        self.created: list[FakeRole] = []

    async def fetch_members(self, limit=None):
        if self.fetch_raises:
            raise discord.HTTPException(types.SimpleNamespace(status=500, reason="x", headers={}), "boom")
        for member in list(self.members):
            yield member

    async def create_role(self, **kwargs):
        role = FakeRole(kwargs.get("name", "role"), 1, permissions=kwargs.get("permissions"))
        self.created.append(role)
        self.roles.append(role)
        return role


def test_humans_only() -> None:
    print("=== only humans get the role ===")
    humans = [FakeMember(1, "vuumm"), FakeMember(2, "olivia")]
    bots = [FakeMember(11, "b1", bot=True), FakeMember(12, "b2", bot=True)]
    guild = FakeGuild([FakeMember(SELF_ID, "self", bot=True), *bots, *humans])

    chaos.bot = types.SimpleNamespace(user=types.SimpleNamespace(id=SELF_ID))
    granted, said = quiet(chaos.inject(guild))
    check("two grants", granted == 2, str(granted))
    check("every human holds the role", all(member.roles for member in humans),
          str([len(m.roles) for m in humans]))
    check("no bot holds the role", not any(member.roles for member in bots),
          str([len(m.roles) for m in bots]))
    check("the caller never grants itself", not any(member.roles for member in guild.members
                                                  if member.id == SELF_ID))
    check("the count is logged", "2 granted, 0 failed" in said, said.strip()[-160:])


def test_bots_only() -> None:
    print("=== a fleet-only guild says so ===")
    bots = [FakeMember(11, "b1", bot=True), FakeMember(12, "b2", bot=True)]
    guild = FakeGuild([FakeMember(SELF_ID, "self", bot=True), *bots])
    granted, said = quiet(chaos.inject(guild))
    check("nothing granted", granted == 0, str(granted))
    check("it says why", "no human members" in said, said.strip()[-160:])
    check("no bot was touched", not any(member.roles for member in bots))


def test_fetch_falls_back_to_cache() -> None:
    print("=== a failed member read falls back to the cache ===")
    humans = [FakeMember(1, "vuumm")]
    guild = FakeGuild([FakeMember(SELF_ID, "self", bot=True), *humans], fetch_raises=True)
    granted, said = quiet(chaos.inject(guild))
    check("the cached human still gets the role", granted == 1, str(granted))
    check("the read did not abort the phase", "1 granted, 0 failed" in said, said.strip()[-160:])


def test_role_reused() -> None:
    print("=== a second run reuses the role ===")
    guild = FakeGuild([FakeMember(SELF_ID, "self", bot=True), FakeMember(1, "vuumm")])
    quiet(chaos.inject(guild))
    quiet(chaos.inject(guild))
    check("only one role was ever created", len(guild.created) == 1, str(len(guild.created)))


def test_no_permission() -> None:
    print("=== no manage_roles means no work ===")
    guild = FakeGuild([FakeMember(1, "vuumm")])
    guild.me.guild_permissions = FakePermissions(manage_roles=False)
    granted, said = quiet(chaos.inject(guild))
    check("nothing granted", granted == 0, str(granted))
    check("it names the permission", "no manage_roles" in said, said.strip()[-160:])
    check("no role was created", not guild.created)


def main() -> int:
    test_humans_only()
    test_bots_only()
    test_fetch_falls_back_to_cache()
    test_role_reused()
    test_no_permission()
    print()
    print(f"{PASSED} passed, {FAILED_CHECKS} failed")
    return 0 if FAILED_CHECKS == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
