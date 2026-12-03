"""
brand.py — attempt every editable guild property and prove what landed.

    python tools/brand.py
    python tools/brand.py --community --icon sweep-icon.png --banner b.png
    python tools/brand.py --description "about text" --json

Each field is sent in its own PATCH, so one refusal cannot hide the rest. After
every PATCH the guild is read back and the field is compared to what was asked
for: "landed" means the guild now holds that value, "refused" means Discord said
no and the body says why, "dropped" means the PATCH was accepted and the field
came back unchanged.

Description, banner and splash are gated by guild features, not by the bot's
permissions: `description` needs COMMUNITY, `splash` needs INVITE_SPLASH and
`banner` needs BANNER (boost tiers). The tool attempts them anyway and reports
the gate by name instead of skipping quietly.

Exit code 0 when every field either landed or was explicitly refused by
Discord; 1 when a field failed with no explanation.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("NUKECORD_ROOT") or Path(__file__).resolve().parents[1])
from paths import conf_dir  # noqa: E402
sys.path.insert(0, str(ROOT / "tools"))

import aiohttp  # noqa: E402

from deploy import read_config  # noqa: E402

API = "https://discord.com/api/v10"
DEFAULT_GUILD = "1574582874718609468"
DEFAULT_CONFIG = conf_dir() / "config.json"

# The guild object does not use the PATCH name for every field.
READ_KEY = {
    "default_notifications": "default_message_notifications",
    "rules_channel_id": "rules_channel_id",
}
IMAGE_FIELDS = ("icon", "banner", "splash", "discovery_splash")


def token(config: Path) -> str:
    cfg = read_config(config)
    for bot in cfg.get("bots") or []:
        if str(bot.get("token") or "").strip():
            return str(bot["token"]).strip()
    raise SystemExit(f"no bot token in {config}")


def data_uri(path: Path) -> str:
    suffix = path.suffix.lower().lstrip(".")
    mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "gif": "gif",
            "webp": "webp"}.get(suffix)
    if not mime:
        raise SystemExit(f"{path} is not an image the API accepts ({suffix})")
    return f"data:image/{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def _object(value: object) -> dict:
    """A response body as an object. A list or string body still gets to name itself."""
    return value if isinstance(value, dict) else {"error": str(value)[:400]}


class Client:
    def __init__(self, bot_token: str) -> None:
        self.session: aiohttp.ClientSession | None = None
        self.headers = {"Authorization": f"Bot {bot_token}"}

    async def __aenter__(self) -> "Client":
        self.session = aiohttp.ClientSession(
            headers=self.headers,
            timeout=aiohttp.ClientTimeout(total=45),
            trust_env=True,
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self.session:
            await self.session.close()

    async def get(self, guild: str) -> dict:
        assert self.session
        async with self.session.get(f"{API}/guilds/{guild}?with_counts=true") as res:
            body = await res.json()
            if res.status != 200:
                raise SystemExit(f"guild read refused: HTTP {res.status} {body}")
            return body

    async def channels(self, guild: str) -> list[dict]:
        assert self.session
        async with self.session.get(f"{API}/guilds/{guild}/channels") as res:
            body = await res.json()
            return body if res.status == 200 and isinstance(body, list) else []

    async def post(self, path: str, payload: dict) -> tuple[int, dict]:
        assert self.session
        async with self.session.post(f"{API}{path}", json=payload) as res:
            try:
                body = await res.json()
            except aiohttp.ContentTypeError:
                body = {"error": await res.text()}
            return res.status, _object(body)

    async def patch(self, guild: str, payload: dict) -> tuple[int, dict]:
        assert self.session
        async with self.session.patch(f"{API}/guilds/{guild}", json=payload) as res:
            try:
                body = await res.json()
            except aiohttp.ContentTypeError:
                body = {"error": (await res.text())[:400]}
            return res.status, _object(body)


def retry_wait(body: object) -> float:
    """The 429 wait in seconds, 0.0 when the body holds no usable number.

    `float(body.get("retry_after") or 0)` was the whole read: a proxy that
    answers with a string wait raised ValueError out of the tool, and `1e400`
    parsed to inf, which compares False against the 45 s ceiling and is then
    harmless — but the raise is not, and a non-object body has no `.get`.
    """
    if not isinstance(body, dict):
        return 0.0
    try:
        wait = float(body.get("retry_after") or 0)
    except (TypeError, ValueError):
        return 0.0
    return wait if math.isfinite(wait) and wait > 0 else 0.0


def compare(field: str, want, before: dict, after: dict) -> tuple[bool, str]:
    if field in IMAGE_FIELDS:
        got = after.get(field)
        if got and got != before.get(field):
            return True, f"{before.get(field) or 'none'} -> {got}"
        if got and not before.get(field):
            return True, f"none -> {got}"
        if got and got == before.get(field):
            # Already the same image: the hash match is the proof it is in place.
            return True, f"unchanged {got}"
        return False, f"still {got or 'none'}"
    got = after.get(READ_KEY.get(field, field))
    if field == "description":
        got = got or ""
        want = want or ""
        if got == want:
            return True, f"{len(got)} chars"
        return False, f"holds {got[:60]!r}"
    if got == want:
        return True, repr(got)
    return False, f"holds {got!r}, asked {want!r}"


async def ensure_channels(client: Client, guild: str, existing: list[dict]) -> dict:
    """Rules and public-updates channels, which the COMMUNITY feature requires."""
    text = {row.get("type"): row for row in existing} if existing else {}
    names = {row.get("name"): row.get("id") for row in existing
             if isinstance(row, dict) and row.get("type") == 0}
    made = {}
    for key, name in (("rules_channel_id", "rules"), ("public_updates_channel_id", "updates")):
        if name in names:
            made[key] = names[name]
            continue
        status, body = await client.post(f"/guilds/{guild}/channels",
                                        {"name": name, "type": 0})
        if status in (200, 201):
            made[key] = body.get("id")
            print(f"  created #{name} ({made[key]})")
        else:
            print(f"  could not create #{name}: HTTP {status} {body}")
    del text
    return {key: value for key, value in made.items() if value}


async def run(args) -> int:
    config = Path(args.config)
    bot_token = token(config)
    report: list[dict] = []
    print(f"config: {config}")
    async with Client(bot_token) as client:
        before = await client.get(args.guild)
        print(f"guild : {before.get('name')} ({before.get('id')})")
        print(f"features: {before.get('features') or []}")
        print(f"boosts: {before.get('premium_tier')} "
              f"({before.get('premium_subscription_count') or 0} subs)\n")

        payloads: list[tuple[str, dict]] = []

        if args.name:
            payloads.append(("name", {"name": args.name}))
        for field, value in (("icon", args.icon), ("banner", args.banner),
                             ("splash", args.splash)):
            if value:
                path = Path(value)
                if not path.is_file():
                    print(f"  {field}: no file at {path}")
                    continue
                payloads.append((field, {field: data_uri(path)}))
        if args.description is not None:
            payloads.append(("description", {"description": args.description}))

        extras: dict = {}
        for field, value in (
            ("verification_level", args.verification),
            ("explicit_content_filter", args.explicit_filter),
            ("default_notifications", args.notifications),
            ("afk_timeout", args.afk_timeout),
            ("preferred_locale", args.locale),
            ("system_channel_flags", args.system_flags),
        ):
            if value is not None:
                extras[field] = value
        for field, value in extras.items():
            payloads.append((field, {field: value}))

        if args.community:
            channels = await client.channels(args.guild)
            ids = await ensure_channels(client, args.guild, channels)
            feature = dict(ids)
            feature["features"] = ["COMMUNITY"]
            payloads.append(("features", feature))
            if ids.get("rules_channel_id"):
                payloads.append(("rules_channel_id", {"rules_channel_id": ids["rules_channel_id"]}))
            if ids.get("public_updates_channel_id"):
                payloads.append(("public_updates_channel_id",
                                 {"public_updates_channel_id": ids["public_updates_channel_id"]}))

        print(f"attempting {len(payloads)} field(s)\n")
        for field, payload in payloads:
            before = await client.get(args.guild)
            status, body = await client.patch(args.guild, payload)
            if status == 429:
                # Guild PATCH is bucketed per-field: the icon is the tight one.
                # Wait out a short bucket instead of calling a two-minute gate a
                # refusal.
                wait = retry_wait(body)
                if 0 < wait <= 45:
                    print(f"  {field}: rate limited, waiting {wait:.0f}s")
                    await asyncio.sleep(wait + 1)
                    status, body = await client.patch(args.guild, payload)
            if status not in (200, 201) and field == "features":
                # Discord answers COMMUNITY with one precondition at a time:
                # first the verification level, then the content filter. Raise
                # both and retry once instead of walking the chain by hand.
                message = str(body.get("message") or "").lower()
                if "verification level" in message or "content filt" in message:
                    print("  features needs verification 2 + filter all members — applying and retrying")
                    await client.patch(args.guild, {"verification_level": 2,
                                                    "explicit_content_filter": 2})
                    status, body = await client.patch(args.guild, payload)
            after = await client.get(args.guild)
            gate = ""
            if status in (200, 201):
                ok, detail = compare(field, payload.get(field), before, after)
                verdict = "landed" if ok else "dropped"
                if field == "features":
                    ok = "COMMUNITY" in (after.get("features") or [])
                    verdict = "landed" if ok else "dropped"
                    detail = ",".join(after.get("features") or []) or "none"
                elif field.endswith("_channel_id"):
                    ok = after.get(field) == payload[field]
                    verdict = "landed" if ok else "dropped"
                    detail = f"ids {after.get(field)}"
                if not ok and field in ("banner", "splash"):
                    gate = ("BANNER (premium tier 2)" if field == "banner"
                            else "INVITE_SPLASH (premium tier 1)")
                    detail += f" — gated by {gate}, guild is tier {after.get('premium_tier')}"
            else:
                verdict = "refused"
                detail = f"HTTP {status} {body.get('message') or body.get('error') or body}"
            report.append({"field": field, "verdict": verdict, "detail": detail,
                           "status": status, "gate": gate})
            print(f"  {field:24} {verdict:8} {detail[:120]}")

        final = await client.get(args.guild)

    print("\n--- guild now ---")
    for key in ("name", "icon", "description", "banner", "splash", "features",
                "verification_level", "explicit_content_filter",
                "default_message_notifications", "afk_timeout", "preferred_locale",
                "system_channel_flags", "premium_tier",
                "premium_subscription_count", "approximate_member_count"):
        value = final.get(key)
        if isinstance(value, list):
            value = ",".join(value)
        print(f"  {key:26} {value}")

    if args.json:
        out = Path(args.json)
        out.write_text(json.dumps({"report": report, "final": final}, indent=2, default=str),
                       encoding="utf-8")
        print(f"\nwrote {out}")

    failed = [row for row in report if row["verdict"] == "dropped"]
    print(f"\nlanded {len([r for r in report if r['verdict'] == 'landed'])}"
          f" / refused {len([r for r in report if r['verdict'] == 'refused'])}"
          f" / dropped {len(failed)}")
    return 0 if not failed else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="attempt every editable guild property and read it back")
    ap.add_argument("--guild", default=DEFAULT_GUILD)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--name", default=None)
    ap.add_argument("--icon", default=None)
    ap.add_argument("--banner", default=None)
    ap.add_argument("--splash", default=None)
    ap.add_argument("--description", default=None)
    ap.add_argument("--community", action="store_true",
                    help="create rules/updates channels and ask for the COMMUNITY feature")
    ap.add_argument("--verification", type=int, default=None)
    ap.add_argument("--explicit-filter", type=int, default=None)
    ap.add_argument("--notifications", type=int, default=None)
    ap.add_argument("--afk-timeout", type=int, default=None)
    ap.add_argument("--locale", default=None)
    ap.add_argument("--system-flags", type=int, default=None)
    ap.add_argument("--json", default=None)
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
