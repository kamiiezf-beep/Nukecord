"""probe_oauth.py — inspect the raw authorize response so the batch can be fixed."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
from paths import conf_dir  # noqa: E402
CONF = conf_dir()
API = "https://discord.com/api/v10"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SUPER = base64.b64encode(
    json.dumps(
        {
            "os": "Windows",
            "browser": "Chrome",
            "device": "",
            "system_locale": "en-US",
            "browser_user_agent": UA,
            "browser_version": "131.0.0.0",
            "os_version": "10",
            "release_channel": "stable",
            "client_build_number": 350000,
        }
    ).encode()
).decode()


async def main() -> None:
    cfg = json.loads((CONF / "config.json").read_text(encoding="utf-8"))
    harvest = json.loads((CONF / "harvest.json").read_text(encoding="utf-8"))
    operator = next(e["token"] for e in harvest["valid"] if not e["validation"].get("bot"))
    bot = cfg["bots"][0]
    app_id = bot["application_id"]
    gid = json.loads((CONF / "sandbox_lock.json").read_text(encoding="utf-8"))["guild_id"]

    headers = {
        "Authorization": operator,
        "User-Agent": UA,
        "X-Super-Properties": SUPER,
        "Content-Type": "application/json",
        "Accept": "*/*",
        "Origin": "https://discord.com",
        "Referer": f"https://discord.com/oauth2/authorize?client_id={app_id}",
    }

    async with aiohttp.ClientSession(headers=headers, cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
        # 1. what does the consent page say for this app?
        url = (
            f"{API}/oauth2/authorize?client_id={app_id}"
            f"&response_type=code&scope=bot+applications.commands"
        )
        async with s.get(url) as r:
            text = await r.text()
            print("GET authorize ->", r.status)
            print("  body:", text[:400].replace("\n", " "))
            for key in ("captcha", "required", "error"):
                if key in text.lower():
                    print(f"  contains {key!r}")

        # 2. the grant itself
        body = {
            "authorize": True,
            "guild_id": gid,
            "permissions": "8",
            "integration_type": 0,
        }

        variants = [
            ("no response_type", f"{API}/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands", dict(body)),
            ("bot scope only", f"{API}/oauth2/authorize?client_id={app_id}&scope=bot", dict(body)),
            ("bare client_id", f"{API}/oauth2/authorize?client_id={app_id}", dict(body)),
            (
                "redirect authorize url",
                f"{API}/oauth2/authorize?client_id={app_id}&response_type=code&scope=bot+applications.commands"
                f"&redirect_uri=https%3A%2F%2Fdiscord.com%2Foauth2%2Fauthorize",
                dict(body),
            ),
            (
                "integration_type 1",
                f"{API}/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands",
                {**body, "integration_type": 1},
            ),
        ]

        for label, url, payload in variants:
            async with s.post(url, json=payload, allow_redirects=False) as r:
                raw = await r.text()
                print(f"\n[{label}] -> {r.status}")
                print("  location:", r.headers.get("Location"))
                print("  body:", raw[:300])


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
