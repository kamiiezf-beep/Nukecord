"""
deploy.py — the headless half of the Deploy tab.

The GUI is a view over this module; `tools/invite.py` still owns what "add a
bot" *means*. `grant()` and `confirm()` are imported, never re-implemented, so a
change to the grant path lands in the panel and the command line at the same
time.

Two token roles, kept separate on purpose:

    operator  a user session. It performs the OAuth2 grant.
    bot       a bot token. Read only, to discover which guilds it is in.

Everything that hits the network lives in `hydrate()`, which the panel runs once
on open and again on Refresh. The panel then repaints from the returned dict, so
switching accounts is a lookup, not a request.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aiohttp  # noqa: E402

from invite import fleet, grant, confirm  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _conf_dir() -> Path:
    """One directory holds config.json, harvest.json and the avatar cache.

    A packaged build ships its code read-only, so the shell relocates this to
    APPDATA. NUKECORD_CONF wins; CONFIG_PATH alone is enough when only the file
    was overridden, and a plain checkout keeps using NukeBotConfig/.
    """
    override = os.environ.get("NUKECORD_CONF") or os.environ.get("NUKECORD_DATA")
    if override:
        return Path(override)
    cfg = os.environ.get("CONFIG_PATH")
    if cfg:
        return Path(cfg).resolve().parent
    return ROOT / "NukeBotConfig"


CONF = _conf_dir()
CONFIG_PATH = Path(os.environ["CONFIG_PATH"]) if os.environ.get("CONFIG_PATH") else CONF / "config.json"
HARVEST_PATH = CONF / "harvest.json"
CACHE_DIR = CONF / "cache"

CDN = "https://cdn.discordapp.com"

# MANAGE_GUILD. A guild without it cannot receive an install grant, so it has no
# business in the picker regardless of what the operator can read.
MANAGE_GUILD = 0x20

# One token, one deadline. A snapshot is two requests, and rest.Client spends
# 20 attempts of up to 20 s each before it gives up: a host that accepts the
# connection and then stalls (or a token sitting on a long 429 bucket) would
# hold hydrate() for hours. hydrate() also holds STATE_LOCK while it waits, so
# every route that repaints the fleet would queue behind one dead token. A row
# with an error is the honest answer; a panel that never opens is not.
PROBE_SECONDS = 45.0

PANEL_DEFAULTS = {
    "account": "",
    "last_guild": "",
    "selected": [],
    "dry_run": False,
    "nuke_all": False,
    # Armed = NUKE launches tools/autopilot.py (nuke → verify → heal → repeat)
    # instead of a single fleet run.
    "auto": False,
    # Tokens pasted into the panel. Saved here rather than in harvest.json so a
    # re-harvest never wipes an account the operator added by hand.
    "tokens": [],
    # The speed preset the operator last clicked. Settings claims it is
    # remembered across restarts, so it has to live in the file, not just in the
    # page's memory — without this key the write was silently dropped.
    "preset": "",
}


# --------------------------------------------------------------------------
# config and panel persistence
# --------------------------------------------------------------------------
def read_config(path: str | os.PathLike | None = None) -> dict:
    target = Path(path) if path else CONFIG_PATH
    if not target.is_file():
        return {}
    try:
        # utf-8-sig, not utf-8: a config saved by an editor that writes a BOM
        # would otherwise fail to parse and read as an empty fleet.
        loaded = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    # A file whose JSON is a list, a number or a bare string parses cleanly and
    # then breaks every caller at the first .get() or ["panel"]. The config is
    # an object or it is nothing: {} is what every caller already means by
    # "nothing saved yet", and ensure_config() seeds it from the shipped file.
    return loaded if isinstance(loaded, dict) else {}


def _text(value) -> str:
    """Any JSON value as a stripped string, without raising on `.strip()`.

    The config and the harvest file are hand-editable and the API replies are
    remote: a token or a display name that arrives as a number, a list or an
    object used to raise AttributeError from `.strip()` on the deploy path,
    which is the panel's whole inventory. `str()` of a junk value is at least a
    value the caller can refuse by name.
    """
    return str(value if value is not None else "").strip()


def read_panel(path: str | os.PathLike | None = None) -> dict:
    """The persisted view state, with every key guaranteed present."""
    stored = read_config(path).get("panel")
    panel = dict(PANEL_DEFAULTS)
    if isinstance(stored, dict):
        for key, default in PANEL_DEFAULTS.items():
            value = stored.get(key, default)
            panel[key] = value if isinstance(value, type(default)) or default is None else default
    return panel


def write_panel(panel: dict, path: str | os.PathLike | None = None) -> bool:
    """Merge the panel block into the live config without touching other keys."""
    target = Path(path) if path else CONFIG_PATH
    data = read_config(target)
    merged = dict(PANEL_DEFAULTS)
    merged.update({k: panel[k] for k in PANEL_DEFAULTS if k in panel})
    data["panel"] = merged
    try:
        # Temp file then replace: a child that opens the config while the panel
        # is saving must see the old file or the new one, never half of either.
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(target)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# token inventory
# --------------------------------------------------------------------------
def bot_roster(cfg: dict) -> list[dict]:
    """The fleet as the panel needs it: stable key, name, token, app id."""
    roster = []
    for index, bot in enumerate(cfg.get("bots") or []):
        if not isinstance(bot, dict):
            continue
        token = _text(bot.get("token"))
        if not token:
            continue
        roster.append(
            {
                "key": f"b{index + 1}",
                "name": _text(bot.get("name")) or f"bot{index + 1}",
                "token": token,
                # application_id is what the grant needs; bot_id is written by
                # the older validate path in the GUI and holds the same value.
                "app_id": _text(bot.get("application_id") or bot.get("bot_id")) or None,
            }
        )
    return roster


def operator_tokens(cfg: dict) -> list[dict]:
    """Every user-session token we hold, best first. Same precedence as invite.py."""
    found: list[dict] = []
    seen: set[str] = set()

    if HARVEST_PATH.is_file():
        try:
            data = json.loads(HARVEST_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        for entry in data.get("valid") or []:
            if not isinstance(entry, dict):
                continue
            token = _text(entry.get("token"))
            if not token or token in seen:
                continue
            validation = entry.get("validation")
            if not isinstance(validation, dict):
                validation = {}
            if validation.get("bot"):
                continue
            seen.add(token)
            found.append(
                {
                    "token": token,
                    "name": _text(validation.get("global_name")
                                  or validation.get("username")) or "operator",
                    "source": "harvest",
                }
            )

    fallback = _text(cfg.get("operator_token"))
    if fallback and fallback not in seen:
        seen.add(fallback)
        found.append({"token": fallback, "name": "operator_token", "source": "config"})

    panel = cfg.get("panel")
    saved = panel.get("tokens") if isinstance(panel, dict) else None
    if isinstance(saved, list):
        for entry in saved:
            if not isinstance(entry, dict):
                continue
            token = _text(entry.get("token"))
            if not token or token in seen:
                continue
            seen.add(token)
            found.append(
                {
                    "token": token,
                    "name": _text(entry.get("name")) or "pasted",
                    "source": "panel",
                }
            )

    return found


def mask(token: str) -> str:
    return token[:10] + "…" + token[-4:] if len(token) > 18 else "••••••••"


def readable_name(me: dict, fallback: str = "account") -> str:
    """Discord display names are often emoji-only. A chip needs letters."""
    me = me or {}
    for value in (me.get("global_name"), me.get("username"), fallback):
        # A container is not a name. `str(["a"])` is "['a']", which has letters
        # in it and would have been shown as a chip.
        if isinstance(value, (list, dict, tuple, set)):
            continue
        text = _text(value)
        if text and any(character.isalnum() for character in text):
            return text
    return fallback or "account"


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------
def ensure_cache() -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR


def avatar_file(user: dict) -> Path:
    """Default avatars are numbered by user id; the file is content addressed."""
    uid = str(user.get("id") or "0")
    avatar = user.get("avatar")
    if avatar:
        return ensure_cache() / f"u_{uid}_{avatar}.png"
    index = (int(uid) >> 22) % 6 if uid.isdigit() else 0
    return ensure_cache() / f"u_{uid}_default{index}.png"


def avatar_url(user: dict) -> str:
    uid = str(user.get("id") or "0")
    avatar = user.get("avatar")
    if avatar:
        return f"{CDN}/avatars/{uid}/{avatar}.png?size=64"
    index = (int(uid) >> 22) % 6 if uid.isdigit() else 0
    return f"{CDN}/embed/avatars/{index}.png"


def guild_icon_file(guild: dict) -> Path | None:
    icon = guild.get("icon")
    if not icon:
        return None
    return ensure_cache() / f"g_{guild.get('id')}_{icon}.png"


def guild_icon_url(guild: dict) -> str | None:
    icon = guild.get("icon")
    if not icon:
        return None
    return f"{CDN}/icons/{guild.get('id')}/{icon}.png?size=64"


async def _download(session: aiohttp.ClientSession, url: str, dest: Path) -> bool:
    if dest.is_file() and dest.stat().st_size > 0:
        return True
    try:
        async with session.get(url) as response:
            if response.status != 200:
                return False
            blob = await response.read()
        if not blob:
            return False
        dest.write_bytes(blob)
        return True
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
        return False


async def _warm_cache(users: list[dict], guilds: list[dict]) -> None:
    """Best effort: a missing icon leaves the row with a placeholder, never a stall."""
    if not users and not guilds:
        return
    tasks = [(avatar_url(u), avatar_file(u)) for u in users if u.get("id")]
    tasks += [
        (url, guild_icon_file(g))
        for g in guilds
        for url in [guild_icon_url(g)]
        if url and guild_icon_file(g) is not None
    ]
    if not tasks:
        return
    ensure_cache()
    gate = asyncio.Semaphore(8)
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=15),
        headers={"User-Agent": "Mozilla/5.0"},
    ) as session:

        async def one(url: str, dest: Path) -> None:
            async with gate:
                await _download(session, url, dest)

        await asyncio.gather(*(one(url, dest) for url, dest in tasks), return_exceptions=True)


# --------------------------------------------------------------------------
# hydration
# --------------------------------------------------------------------------
def explain_error(exc: Exception) -> str:
    """A panel-shaped sentence for a probe that failed.

    The first thing a new operator does is paste a token, and what a bad one
    showed them was `RestError: GET /users/@me -> 401: {'message': '401:
    Unauthorized', 'code': 0}` — an exception class and a raw dict. The status
    is the whole answer; the dict is noise.
    """
    status = getattr(exc, "status", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    if status == 401:
        return "Discord rejected that token (401) — copy it again from the app"
    if status == 403:
        return "Discord refused that account (403) — it may be locked or flagged"
    if status == 429:
        return "Discord is rate limiting that account — try again in a minute"
    if status is not None:
        return f"Discord answered {status} for that token"
    if isinstance(exc, TimeoutError):
        return "Discord did not answer in time"
    name = type(exc).__name__
    text = str(exc).strip()
    if "Connector" in name or "connector" in text.lower() or "resolve" in text.lower():
        return "could not reach Discord — check the connection or a proxy setting"
    return f"{name}: {text}"[:160]


async def _snapshot_now(token: str, label: str, with_counts: bool) -> dict:
    from rest import Client

    record = {"ok": False, "me": {}, "guilds": [], "error": ""}
    try:
        async with Client(token, label=label, rps=6, concurrency=4) as client:
            me = await client.identify()
            record["me"] = {
                "id": str(me.get("id") or ""),
                "username": me.get("username") or label,
                "global_name": me.get("global_name") or "",
                "avatar": me.get("avatar"),
                "bot": bool(me.get("bot")),
            }
            record["guilds"] = await client.guilds(with_counts=with_counts)
            record["ok"] = True
    except Exception as exc:  # a dead token must not take the panel down
        record["error"] = explain_error(exc)
    return record


async def _snapshot(token: str, label: str, with_counts: bool) -> dict:
    """One account, bounded by ``PROBE_SECONDS``.

    The timeout has to wrap the whole snapshot rather than sit on each request:
    rest.Client retries 429s and 5xx with its own sleeps, so the deadline that
    matters is the one on the caller. Cancelling it also closes the client's
    aiohttp sessions on the way out.
    """
    record = {"ok": False, "me": {}, "guilds": [], "error": ""}
    try:
        return await asyncio.wait_for(
            _snapshot_now(token, label, with_counts), PROBE_SECONDS
        )
    except TimeoutError:  # asyncio.TimeoutError is this same class on 3.11+
        record["error"] = f"no answer in {PROBE_SECONDS:g}s"
    except Exception as exc:  # noqa: BLE001 - a dead token is a row, not a crash
        record["error"] = explain_error(exc)
    return record


def is_manageable(guild: dict) -> bool:
    if guild.get("owner"):
        return True
    try:
        return bool(int(guild.get("permissions") or 0) & MANAGE_GUILD)
    except (TypeError, ValueError):
        return False


async def probe_account(token: str, label: str = "pasted") -> dict:
    """Validate a pasted token and warm its icon cache. Additive, never raises."""
    record = await _snapshot(token, label, True)
    record["label"] = readable_name(record.get("me") or {}, label)
    record["source"] = "panel"
    record["token"] = token
    record["manageable"] = [g for g in record.get("guilds") or [] if is_manageable(g)]
    if record.get("ok"):
        await _warm_cache(
            [record["me"]] if record.get("me") else [],
            list(record.get("guilds") or []),
        )
    return record


async def hydrate(cfg: dict, path: str | os.PathLike | None = None) -> dict:
    """Resolve every token once. Returns the dict the panel repaints from."""
    operators = operator_tokens(cfg)
    roster = bot_roster(cfg)

    account_jobs = [_snapshot(a["token"], a["name"], True) for a in operators]
    bot_jobs = [_snapshot(b["token"], b["name"], False) for b in roster]

    accounts = await asyncio.gather(*account_jobs) if account_jobs else []
    bots = await asyncio.gather(*bot_jobs) if bot_jobs else []

    account_map = {}
    for entry, record in zip(operators, accounts):
        me = record.get("me") or {}
        # The harvest copy of global_name is whatever the browser profile held,
        # sometimes mojibake. The live identity wins when we have it.
        record["label"] = readable_name(me, entry["name"])
        record["source"] = entry["source"]
        record["token"] = entry["token"]
        record["manageable"] = [g for g in record.get("guilds") or [] if is_manageable(g)]
        account_map[entry["token"]] = record

    bot_map = {}
    for entry, record in zip(roster, bots):
        record["key"] = entry["key"]
        record["name"] = entry["name"]
        record["app_id"] = entry["app_id"]
        record["token"] = entry["token"]
        record["guild_ids"] = {str(g.get("id")) for g in record.get("guilds") or []}
        bot_map[entry["key"]] = record

    users = [r["me"] for r in account_map.values() if r.get("me")]
    users += [r["me"] for r in bot_map.values() if r.get("me")]
    guilds = [g for r in account_map.values() for g in r.get("guilds") or []]
    await _warm_cache(users, guilds)

    return {"accounts": account_map, "bots": bot_map}


# --------------------------------------------------------------------------
# grants
# --------------------------------------------------------------------------
async def first_text_channel(operator, guild_id: str) -> str | None:
    channels = await operator.try_request("GET", f"/guilds/{guild_id}/channels") or []
    for channel in channels:
        if channel.get("type") == 0:
            return str(channel.get("id"))
    return None


async def grant_missing(
    operator_token: str,
    guild_id: str,
    bots: list[dict],
    on_event=None,
) -> dict:
    """Grant each bot in turn, then verify against the bot's own guild list.

    `on_event` fires per bot as the outcome lands, so the panel can log a line
    the moment it is true instead of after the batch drains. It runs on the
    calling thread's loop — the GUI hands over a thread-safe poster.
    """
    from rest import Client

    outcomes: list[dict] = []
    present: dict[str, bool] = {}

    async with Client(operator_token, label="operator", rps=3, concurrency=2) as operator:
        me = await operator.identify()
        if me.get("_is_bot"):
            return {
                "ok": False,
                "error": "operator token is a bot — grants need a user session",
                "outcomes": outcomes,
                "present": present,
            }
        channel_id = await first_text_channel(operator, guild_id)
        for bot in bots:
            outcome = await grant(operator, guild_id, channel_id, bot)
            record = {
                "name": outcome.name,
                "status": outcome.status,
                "detail": outcome.detail,
                "ms": outcome.ms,
                "in_guild": None,
            }
            outcomes.append(record)
            if on_event:
                on_event(dict(record))
        present = await confirm(operator, guild_id, bots)

    for record in outcomes:
        record["in_guild"] = bool(present.get(record["name"]))
    return {"ok": True, "error": "", "outcomes": outcomes, "present": present}


def missing_bots(roster: list[dict], bots: dict, guild_id: str, selected: list[str]) -> list[dict]:
    """Fleet entries that are selected, alive, and absent from the guild."""
    out = []
    for bot in roster:
        if selected and bot["key"] not in selected:
            continue
        live = bots.get(bot["key"]) or {}
        if not live.get("ok"):
            continue
        if guild_id in (live.get("guild_ids") or set()):
            continue
        out.append(bot)
    return out


def present_count(roster: list[dict], bots: dict, guild_id: str) -> int:
    """Only live tokens count. A dead token's last known state is not a green dot."""
    total = 0
    for bot in roster:
        record = bots.get(bot["key"]) or {}
        if record.get("ok") and guild_id in (record.get("guild_ids") or set()):
            total += 1
    return total


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="hydrate the deploy inventory and print it")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    cfg = read_config(args.config)
    state = asyncio.run(hydrate(cfg, args.config))
    print("accounts")
    for token, record in state["accounts"].items():
        guilds = len(record.get("guilds") or [])
        print(f"  {record['label']:<18} ok={record['ok']!s:<5} guilds={guilds:<3} {record['error']}")
    print("bots")
    for key, record in state["bots"].items():
        print(f"  {key} {record['name']:<22} in={len(record['guild_ids']):<3} {record['error']}")
