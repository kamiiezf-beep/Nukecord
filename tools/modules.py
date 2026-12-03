"""
modules.py — the catalogue the panel paints and the launcher runs.

One entry per attack module in ``functions/``. The name, the description, the
fields and the environment variable each field becomes all live here, so the
button in the window and the command line in the docs cannot drift apart.

Nothing in this file imports discord, spawns anything, or reads a token: it is
a table. ``tools/run_module.py`` turns an entry plus a few values into argv and
environment, and the panel renders the same entry as a card.

Field kinds
-----------
int     bounded integer, clamped to min/max before it reaches a process
bool    switch, exported as "1" or "0"
text    free string, exported verbatim
phases  not an environment variable: the Omega phase list, edited in place in
        config.json through /api/settings

Scope
-----
Every module honours ``GUILD_IDS`` (see ``core.target_guilds``). Empty means
every guild the token is in; the launcher sets it from the picked server, so a
click in the window can never escape the server that was picked.
"""
from __future__ import annotations

from typing import Any

__all__ = ["MODULES", "ORDER", "get", "public", "env_for", "field_by_env"]

# A text field ends up inside a command-line argument. Windows refuses a command
# line past 32k characters, so a value longer than this could never reach the
# child at all — the spawn raised and the panel answered 500. Refuse it here, by
# name, where the caller can fix it.
TEXT_MAX = 4000


MODULES: list[dict[str, Any]] = [
    {
        "key": "nuke",
        "name": "Nuke",
        "tag": "NUKE",
        "script": "nuke.py",
        "group": "rebuild",
        "summary": "Wipe and rebuild one server: channels, name, icon, then flood.",
        "detail": (
            "Deletes every channel and thread it can, rebuilds the channel budget "
            "from Content, renames the server and sets the icon, then saturates each "
            "new channel with the message pool. One pass, then the process exits."
        ),
        "fields": [],
        "bounded": True,
        "per_bot": True,
    },
    {
        "key": "super_nuke",
        "name": "Super Nuke",
        "tag": "SUPER NUKE",
        "script": "super_nuke.py",
        "group": "rebuild",
        "summary": "Multi-bot channel saturation — the whole fleet builds one range of channels.",
        "detail": (
            "Splits the channel budget across every bot you picked: bot 1 builds the "
            "first quarter of snuke-000…, bot 2 the next, and so on, so four bots build "
            "four different slices instead of racing each other. Missing channels are "
            "created, existing ones are reused, then every channel is flooded."
        ),
        "fields": [
            {
                "key": "channels",
                "label": "channels",
                "env": "SN_CHANNELS",
                "kind": "int",
                "default": 250,
                "min": 1,
                "max": 500,
                "help": "Total across the fleet, not per bot. Discord caps a guild at 500.",
            },
            {
                "key": "seconds",
                "label": "flood for",
                "env": "SN_SECONDS",
                "kind": "int",
                "default": 60,
                "min": 0,
                "max": 3600,
                "unit": "s",
                "help": "0 means keep flooding until you press Stop.",
            },
            {
                "key": "concurrency",
                "label": "create workers",
                "env": "SN_CONCURRENCY",
                "kind": "int",
                "default": 16,
                "min": 1,
                "max": 40,
                "help": "Channel creation at once. Higher finishes sooner and trips 429s harder.",
            },
            {
                "key": "flood_concurrency",
                "label": "flood workers",
                "env": "SN_FLOOD_CONCURRENCY",
                "kind": "int",
                "default": 64,
                "min": 1,
                "max": 100,
                "help": "Channels written to at once. The per-channel bucket is 5 per 5s.",
            },
            {
                "key": "messages",
                "label": "message pool",
                "env": "BOT_MESSAGES",
                "kind": "text",
                "default": "@everyone @here NUKE",
                "help": "Separate several with || — {i} becomes the message index.",
            },
        ],
        "bounded": False,
        "per_bot": True,
    },
    {
        "key": "loop",
        "name": "Loop",
        "tag": "LOOP MODE",
        "script": "loop.py",
        "group": "rebuild",
        "summary": "The original endless rebuild loop — delete, create, flood, sleep, again.",
        "detail": (
            "One cycle deletes the channels it can, creates up to 50 new ones and floods "
            "them, then sleeps two seconds and repeats. No verify, no heal, no supervisor: "
            "this is the raw loop. For the version that checks its own work, use Autopilot."
        ),
        "fields": [
            {
                "key": "cycles",
                "label": "cycles",
                "env": "LOOP_CYCLES",
                "kind": "int",
                "default": 0,
                "min": 0,
                "max": 9999,
                "help": "0 means forever. Set 1 for a single pass.",
            }
        ],
        "bounded": False,
        "per_bot": True,
    },
    {
        "key": "purge",
        "name": "Total Purge",
        "tag": "TOTAL PURGE",
        "script": "purge.py",
        "group": "destroy",
        "summary": "Wipe, rebrand, ban wave, then lockdown that keeps the server dead.",
        "detail": (
            "Deletes every channel and thread, rewrites the server identity, bans the "
            "members it can, then enters lockdown: new channels are deleted as they "
            "appear and new members are banned on join. Lockdown is the part that runs "
            "until you stop it."
        ),
        "fields": [
            {
                "key": "lockdown_cycles",
                "label": "lockdown ticks",
                "env": "LOCKDOWN_CYCLES",
                "kind": "int",
                "default": 0,
                "min": 0,
                "max": 9999,
                "help": "0 means lockdown never stops. Set 1 to wipe and leave it there.",
            }
        ],
        "bounded": False,
        "per_bot": True,
    },
    {
        "key": "silent",
        "name": "Silent Ban",
        "tag": "SILENT BAN",
        "script": "silent.py",
        "group": "destroy",
        "summary": "Mass ban with no channel noise — nobody sees a message.",
        "detail": (
            "Walks the full member list and bans everyone without administrator or "
            "manage-server, through the shared rate governor. No channels are touched, "
            "nothing is posted, so the server looks untouched until the member list is read."
        ),
        "fields": [],
        "bounded": True,
        "per_bot": True,
    },
    {
        "key": "chaos",
        "name": "Chaos Mode",
        "tag": "CHAOS MODE",
        "script": "chaos.py",
        "group": "destroy",
        "summary": "Gives every human member an all-permissions role.",
        "detail": (
            "Creates a role called Member with every permission, lifts it above the bot's "
            "own role, and grants it to every human in the server. A second run reuses the "
            "role it already made instead of stacking duplicates."
        ),
        "fields": [],
        "bounded": True,
        "per_bot": True,
    },
    {
        "key": "dm",
        "name": "Mass DM",
        "tag": "MASS DM",
        "script": "dm.py",
        "group": "reach",
        "summary": "DMs every member from the DM pool, as an embed.",
        "detail": (
            "Reads the DM pool from Content and sends one embed per human member through "
            "the shared governor. DMs share one of Discord's tightest buckets, so this is "
            "slow by design; a member who blocks DMs is skipped, not retried."
        ),
        "fields": [],
        "bounded": True,
        "per_bot": True,
    },
    {
        "key": "webhook",
        "name": "Webhook Spam",
        "tag": "WEBHOOK SPAM",
        "script": "webhook.py",
        "group": "reach",
        "summary": "Creates a webhook per channel and floods through it.",
        "detail": (
            "One webhook identity per channel, named from the webhook name template, "
            "posting the webhook message pool. Messages arrive from a hook instead of "
            "the bot, and the hook is deleted after the burst."
        ),
        "fields": [],
        "bounded": True,
        "per_bot": True,
    },
    {
        "key": "clean",
        "name": "Clean Exit",
        "tag": "CLEAN EXIT",
        "script": "clean.py",
        "group": "reach",
        "summary": "Burn the footprint: delete the server if the bot owns it, otherwise leave.",
        "detail": (
            "The last thing you run. A bot that owns the guild deletes it outright; any "
            "other guild is left. Run it after the noise so the account is not sitting in "
            "a wrecked server with your token still attached."
        ),
        "fields": [],
        "bounded": True,
        "per_bot": True,
    },
    {
        "key": "omega",
        "name": "Omega",
        "tag": "OMEGA",
        "script": "omega.py",
        "group": "pipeline",
        "summary": "The full pipeline — every phase in order, with autonuke behind it.",
        "detail": (
            "Rebrand, invites, roles, emoji, purge, create, flood, webhooks, threads, ban, "
            "god, DM — each phase sharded across the fleet so five bots do not each try to "
            "build the whole budget. This is what the Deploy button runs; here you can "
            "pick the phases yourself."
        ),
        "fields": [
            {
                "key": "oneshot",
                "label": "one shot",
                "env": "OMEGA_ONESHOT",
                "kind": "bool",
                "default": True,
                "help": "On: run the phases and exit. Off: stay on autonuke and keep the server dead.",
            }
        ],
        "phases": True,
        "bounded": True,
        "per_bot": True,
    },
]

ORDER: list[str] = [module["key"] for module in MODULES]
_BY_KEY = {module["key"]: module for module in MODULES}


def get(key: str) -> dict[str, Any] | None:
    """The entry for a key, or None. Keys are case-insensitive and accept a space."""
    return _BY_KEY.get(str(key or "").strip().lower().replace(" ", "_"))


def public() -> list[dict[str, Any]]:
    """The catalogue as the panel consumes it — no internal keys to leak."""
    return [
        {
            "key": module["key"],
            "name": module["name"],
            "tag": module["tag"],
            "group": module["group"],
            "summary": module["summary"],
            "detail": module["detail"],
            "fields": [dict(field) for field in module["fields"]],
            "phases": bool(module.get("phases")),
            "bounded": module["bounded"],
            "per_bot": module["per_bot"],
        }
        for module in MODULES
    ]


def field_by_env(module: dict[str, Any], env: str) -> dict[str, Any] | None:
    for field in module["fields"]:
        if field["env"] == env:
            return field
    return None


def _coerce(field: dict[str, Any], value: Any) -> str:
    """One value, validated against its field, as the string a child will read.

    A bad value is a refused run, never a silently different one: an int that is
    not a number raises instead of exporting something the module will parse as
    zero and act on.
    """
    kind = field["kind"]
    if kind == "bool":
        if isinstance(value, str):
            return "1" if value.strip().lower() in ("1", "true", "yes", "on") else "0"
        return "1" if value else "0"
    if kind == "int":
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field['key']}: not a number ({value!r})") from exc
        return str(max(int(field["min"]), min(number, int(field["max"]))))
    text = str(value if value is not None else "").strip()
    if not text and field.get("default"):
        text = str(field["default"])
    if len(text) > TEXT_MAX:
        raise ValueError(
            f"{field['key']}: {len(text)} characters — the limit is {TEXT_MAX}")
    return text


def env_for(module: dict[str, Any], values: dict[str, Any] | None) -> dict[str, str]:
    """Environment overrides for one module, from the panel's field values.

    Only fields this module declares are accepted. An unknown key is a bug in
    the caller and raises, because a typo that silently does nothing is how a
    run looks right and behaves wrong.
    """
    values = values or {}
    declared = {field["key"] for field in module["fields"]}
    unknown = sorted(set(values) - declared)
    if unknown:
        raise ValueError(f"{module['key']}: unknown field(s) {', '.join(unknown)}")

    env: dict[str, str] = {}
    for field in module["fields"]:
        if field["key"] in values:
            env[field["env"]] = _coerce(field, values[field["key"]])
        elif field.get("default") is not None:
            env[field["env"]] = _coerce(field, field["default"])
    return env
