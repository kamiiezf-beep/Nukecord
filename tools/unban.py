"""Lift a ban so a bot can be re-invited after a live ban test."""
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


def request(tok: str, method: str, path: str):
    req = urllib.request.Request(
        API + path,
        method=method,
        headers={"Authorization": "Bot " + tok, "User-Agent": "nukecord-live"},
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


def main(argv: list[str]) -> int:
    cfg = json.loads((conf_dir() / "config.json").read_text(encoding="utf-8"))
    tok = cfg["bots"][0]["token"]
    if len(argv) > 1 and argv[1] == "list":
        code, bans = request(tok, "GET", f"/guilds/{GUILD}/bans")
        print(code, json.dumps(bans)[:600])
        return 0
    for user_id in argv[1:]:
        code, body = request(tok, "DELETE", f"/guilds/{GUILD}/bans/{user_id}")
        print(f"unban {user_id}: {code} {json.dumps(body)[:120] if body else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
