"""Temporarily drop a bot's administrator permission so Silent Ban has targets.

A bot invited with ``permissions=8`` gets a managed role carrying administrator,
and Silent Ban correctly refuses to target administrators — they cannot be
banned from below anyway. That makes the module untestable in a fleet-only
guild, so this flips one bot's managed role to no permissions, and can put it
back.

Usage:
    python tools/_strip_admin.py show
    python tools/_strip_admin.py off <bot_user_id>
    python tools/_strip_admin.py on  <bot_user_id>
"""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from paths import conf_dir  # noqa: E402

API = "https://discord.com/api/v10"
GUILD = "1576774477264457858"
ADMIN = 0x8


def request(tok: str, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bot " + tok,
            "User-Agent": "nukecord-live",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def managed_role(tok: str, bot_id: str) -> dict | None:
    code, roles = request(tok, "GET", f"/guilds/{GUILD}/roles")
    if code != 200:
        print(f"roles read failed: {code} {roles}")
        return None
    for role in roles:
        tags = role.get("tags") or {}
        if str(tags.get("bot_id") or "") == str(bot_id):
            return role
    return None


def main(argv: list[str]) -> int:
    cfg = json.loads((conf_dir() / "config.json").read_text(encoding="utf-8"))
    tok = cfg["bots"][0]["token"]
    action = argv[1] if len(argv) > 1 else "show"

    if action == "show":
        code, roles = request(tok, "GET", f"/guilds/{GUILD}/roles")
        if code != 200:
            print(f"roles read failed: {code} {roles}")
            return 1
        for role in roles:
            tags = role.get("tags") or {}
            if tags.get("bot_id"):
                perms = int(role.get("permissions") or 0)
                print(f"{role['name']:24s} bot={tags['bot_id']} "
                      f"admin={bool(perms & ADMIN)} perms={perms:#x}")
        return 0

    bot_id = argv[2] if len(argv) > 2 else ""
    role = managed_role(tok, bot_id)
    if not role:
        print(f"no managed role for bot {bot_id}")
        return 1
    want_admin = action == "on"
    code, body = request(tok, "PATCH", f"/guilds/{GUILD}/roles/{role['id']}",
                         {"permissions": "8" if want_admin else "0"})
    print(f"{action} {role['name']}: {code} "
          f"admin={bool(int(body.get('permissions') or 0) & ADMIN) if code == 200 else body}")
    return 0 if code == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
