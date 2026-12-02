"""wire_bots.py — write the five bot tokens into the live config and print invites.

Tokens never live in this file. They are read from NukeBotConfig/bots.local.json
(gitignored) or from the NUKECORD_BOTS environment variable. Run this once on a
fresh checkout and the live config is populated; the repo stays clean.

bots.local.json shape:
    [
      {"key": "b1", "name": "Kai Cenat Barber", "token": "...", "app_id": "..."},
      ...
    ]
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
from paths import conf_dir  # noqa: E402
CONF = conf_dir()
BOTS_FILE = CONF / "bots.local.json"

OMEGA = {
    "channels": 60,
    "channel_concurrency": 10,
    "messages_per_channel": 12,
    "webhook_messages_per_channel": 15,
    "threads_per_channel": 3,
    "roles_to_create": 5,
    "ban_members": True,
    "mass_dm": True,
    "god_role": True,
    "autonuke": True,
    "leave_after": False,
}

_REQUIRED = ("key", "name", "token", "app_id")


def load_bots() -> list[dict]:
    """Return the bot roster, or exit with a message naming what is missing."""
    if BOTS_FILE.is_file():
        try:
            data = json.loads(BOTS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{BOTS_FILE} is not valid JSON: {exc}") from exc
    else:
        env = os.environ.get("NUKECORD_BOTS")
        if not env:
            raise SystemExit(
                f"no bot roster found.\n"
                f"  create {BOTS_FILE} (gitignored) or set NUKECORD_BOTS\n"
                f'  shape: [{{"key":"b1","name":"...","token":"...","app_id":"..."}}]'
            )
        try:
            data = json.loads(env)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"NUKECORD_BOTS is not valid JSON: {exc}") from exc

    if not isinstance(data, list) or not data:
        raise SystemExit("bot roster must be a non-empty JSON array")

    for index, bot in enumerate(data):
        if not isinstance(bot, dict):
            raise SystemExit(f"bot #{index} is not an object")
        missing = [key for key in _REQUIRED if not bot.get(key)]
        if missing:
            raise SystemExit(f"bot #{index} missing: {', '.join(missing)}")

    return data


def main() -> int:
    bots = load_bots()
    CONF.mkdir(parents=True, exist_ok=True)
    path = CONF / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    cfg["token"] = bots[0]["token"]
    cfg["bots"] = [
        {
            "name": bot["name"],
            "token": bot["token"],
            "valid": True,
            "assigned_module": None,
            "application_id": bot["app_id"],
        }
        for bot in bots
    ]
    cfg.setdefault("server_name", "owned by ollie")
    cfg.setdefault("channel_name", "nuked")
    cfg.setdefault("channel_count", 60)
    cfg.setdefault("server_icon_path", "")
    cfg.setdefault("webhook_name", "omega-{rand}")
    cfg.setdefault("channel_messages", ["@everyone nuked", "@everyone owned", "@everyone omega"])
    cfg.setdefault("webhook_messages", ["@everyone hooked", "@everyone owned"])
    cfg.setdefault("dm_messages", ["you got cooked"])
    cfg.setdefault("speed_preset", "max")
    if not isinstance(cfg.get("omega"), dict):
        cfg["omega"] = dict(OMEGA)

    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    print(f"roster : {BOTS_FILE if BOTS_FILE.is_file() else 'NUKECORD_BOTS'}")
    print(f"config : {path}")
    print(f"bots   : {len(cfg['bots'])}")
    print()
    print("invite links — open, select the sandbox guild, Authorize:")
    for bot in bots:
        print(
            f"  {bot['name']:<22} "
            f"https://discord.com/oauth2/authorize?client_id={bot['app_id']}"
            f"&permissions=8&scope=bot"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
