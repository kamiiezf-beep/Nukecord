"""
app.py — the Nukecord control API.

The engine is untouched: this process is a thin JSON layer over the same
modules and CLIs the Tk panel used. `tools/deploy.py` supplies the inventory,
`tools/nuke_fleet.py` and `tools/autopilot.py` are spawned as children exactly
as `gui.py` spawned them, and their stdout is relayed verbatim to the browser.

    python web/server/app.py --port 0

Prints `NUKECORD_PORT=<port>` on stdout once bound, which is how the Electron
shell learns where to connect. Everything is 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import itertools
import json
import math
import os
import random
import re
import sys
import time
from collections import deque
from pathlib import Path

ROOT = (
    Path(os.environ["NUKECORD_ROOT"]).resolve()
    if os.environ.get("NUKECORD_ROOT")
    else Path(__file__).resolve().parents[2]
)
TOOLS = ROOT / "tools"
FUNCTIONS = ROOT / "functions"
for entry in (str(TOOLS), str(FUNCTIONS), str(ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from aiohttp import ContentTypeError, web  # noqa: E402

import deploy  # noqa: E402
import modules as module_catalogue  # noqa: E402
from settings import SPEED_PRESETS  # noqa: E402
from supervisor import Supervisor, clamp_retries  # noqa: E402

# Packaged runs keep their mutable state in the user's app-data directory: the
# install directory is read-only for a portable exe, and harvest.json is user
# data that must survive an upgrade. Rebind the module's paths before anything
# reads them.
_DATA = os.environ.get("NUKECORD_DATA")
if _DATA:
    _home = Path(_DATA)
    _home.mkdir(parents=True, exist_ok=True)
    deploy.CONF = _home
    # CONFIG_PATH is computed at import from the old CONF, so rebinding CONF
    # alone leaves the config reads and writes pointing outside the data dir.
    # Every knob moves together or the panel ends up with two homes.
    deploy.CONFIG_PATH = _home / "config.json"
    deploy.HARVEST_PATH = _home / "harvest.json"
    deploy.CACHE_DIR = _home / "cache"

TEMP = Path(os.environ.get("TEMP", os.environ.get("TMP", "."))) / "opencode"
TEMP.mkdir(parents=True, exist_ok=True)

# JSON has no bound on a number's size, and Python parses 1e400 into `inf`.
# int(inf) raises OverflowError, which is not a ValueError — an unguarded
# coerce turned a hand-typed "cycles": 1e400 into a 500 on the arm route. Every
# number read from a body or a file catches this tuple instead.
BAD_NUMBER = (TypeError, ValueError, OverflowError)

# The longest wait a 429 body is allowed to advertise in a panel response. The
# guild-image bucket closes for up to an hour; anything past that is a proxy
# quoting a number no real bucket uses.
RETRY_WAIT_MAX = 3600.0


def _retry_wait(text: str, default: float = 0.0) -> float:
    """The ``retry_after`` in a 429 body, finite and bounded.

    Three shapes used to get through raw: a body that is valid JSON but not an
    object (``.get`` on a list raised AttributeError), a string wait (``float``
    raised ValueError outside the narrow catch at one call site), and ``1e400``,
    which parses to ``inf`` and then shipped as ``Infinity`` — valid Python
    JSON, rejected by ``res.json()`` in the browser, so one tight bucket blanked
    the whole panel. An infinite wait reads as the ceiling: the bucket does
    reopen, and "try again in 3600s" is true where "0s" is not.
    """
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return default
    if not isinstance(body, dict):
        return default
    try:
        seconds = float(body.get("retry_after") or default)
    except BAD_NUMBER:
        return default
    if not math.isfinite(seconds):
        return RETRY_WAIT_MAX
    return max(0.0, min(seconds, RETRY_WAIT_MAX))

# The build number the top bar prints. Nothing checked it before: the panel had
# no way to tell a 2.3.2 from a 2.3.35, and a bug report opened with "the latest
# version" told the reader nothing.
_VERSION_OK = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]{1,24})?$")


def _app_version() -> str:
    """The version this build was stamped with, or "" when nothing says.

    The packaged server cannot read ``web/electron/package.json`` — it lives
    inside the asar, not in resources — so the Electron shell hands over the
    number it was built with in ``NUKECORD_VERSION``. A dev run has no shell,
    and the package.json beside this server is the same number electron-builder
    stamps the exe with.
    """
    env = (os.environ.get("NUKECORD_VERSION") or "").strip()
    if _VERSION_OK.match(env):
        return env
    for candidate in (
        Path(__file__).resolve().parent.parent / "electron" / "package.json",
        Path(os.environ.get("NUKECORD_ROOT") or ".") / "electron" / "package.json",
    ):
        try:
            blob = json.loads(candidate.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        value = str((blob or {}).get("version") or "").strip()
        if _VERSION_OK.match(value):
            return value
    return ""


APP_VERSION = _app_version()

# ---------------------------------------------------------------------------
# log ring + broadcast
# ---------------------------------------------------------------------------
LOG_LIMIT = 4000
LOG: deque[dict] = deque(maxlen=LOG_LIMIT)
CLIENTS: set[asyncio.Queue] = set()
_seq = 0


# A summary line reports counts, not a verdict. "failed': 0" is the shape a
# phase dict prints, and the quote between the word and the colon is why the
# old `fail(ed)?[=:]?\s*0` never matched it.
_FAIL_COUNT = re.compile(r"fail(?:ed|ure|ures)?\s*['\"]?\s*[:=]?\s*(\d+)")
# "0 failed" and "0 failures" read backwards. The -ed/-ures form is required:
# a bare "fail" after a number is the second half of "ok=25 fail=0".
_FAIL_BEFORE = re.compile(r"(\d+)\s+(?:failed|failures?)\b")
_ZERO_ERRORS = re.compile(r"\berrors?\s*['\"]?\s*[:=]\s*0\b")


def _classify(text: str) -> str:
    low = text.lower()
    if any(word in low for word in ("traceback", "error", "failed", "fail=", "fail:", "exception", "failure")):
        # Every failure count in the line has to be zero for it to be clean.
        # "failed: 0" and "0 failures" are the same report; a bare failure word
        # with no number beside it is still red.
        counts = [int(n) for n in _FAIL_COUNT.findall(low)]
        counts += [int(n) for n in _FAIL_BEFORE.findall(low)]
        if counts:
            return "bad" if max(counts) else "info"
        if _ZERO_ERRORS.search(low):
            return "info"
        return "bad"
    if any(word in low for word in ("clean", " ok", "ok ·", "done", "verified", "claimed")):
        return "good"
    if any(word in low for word in ("warn", "429", "rate limit", "throttl", "retry")):
        return "warn"
    return "info"


def log(text: str, level: str | None = None) -> None:
    global _seq
    _seq += 1
    record = {
        "seq": _seq,
        "ts": time.time(),
        "level": level or _classify(text),
        "text": text.rstrip("\r\n"),
    }
    LOG.append(record)
    if SUP is not None:
        SUP.note_line(record["text"])
    dead = []
    for queue in CLIENTS:
        try:
            queue.put_nowait(record)
        except asyncio.QueueFull:
            dead.append(queue)
    for queue in dead:
        CLIENTS.discard(queue)


# The supervisor is created after `log` so it can emit into the same ring the
# browser reads; `log` guards the other direction with the None check above.
SUP: Supervisor | None = None


def state_home() -> Path:
    """The one directory the panel writes beside the config it is bound to.

    There used to be three answers here: NUKECORD_DATA for the supervisor,
    deploy.CONF for tokens, and config_path().parent for runs, verify and
    media. In the packaged app they happened to agree; point CONFIG_PATH at
    another profile and the supervisor came along from the old one, spec and
    history included.
    """
    home = config_path().parent
    home.mkdir(parents=True, exist_ok=True)
    return home


def supervisor() -> Supervisor:
    global SUP
    if SUP is None:
        SUP = Supervisor(state_home() / "supervisor.json", emit=log)
    return SUP


# ---------------------------------------------------------------------------
# inventory cache
# ---------------------------------------------------------------------------
STATE: dict = {"data": None, "at": 0.0, "busy": False}
STATE_LOCK = asyncio.Lock()


def config_path() -> Path:
    override = os.environ.get("CONFIG_PATH")
    return Path(override) if override else deploy.CONFIG_PATH


def atomic_write_json(target: Path, payload) -> None:
    """Write JSON so a reader never sees half a file.

    Every child process opens config.json at start-up and verify.py opens it on
    every read-back. ``Path.write_text`` truncates first and fills after, so a
    module that started in that window parsed an empty or half-written file and
    died on the first key it wanted. The temp file lives in the same directory
    so the replace stays on one volume and is atomic.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    # Windows refuses to replace a file another process has open without
    # FILE_SHARE_DELETE, and a child reading its config holds it for a few
    # milliseconds. Three short retries cover the read instead of turning a
    # save into an error the operator cannot do anything about.
    for attempt in range(4):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.02)


def seed_config_path() -> Path | None:
    """The shipped config, wherever this build keeps it.

    Packaged, Electron copies `seed/` to the resource root; a source checkout
    keeps it beside the Electron app. Either is valid; neither is required.
    """
    for candidate in (
        ROOT / "seed" / "config.json",
        ROOT / "electron" / "seed" / "config.json",
        ROOT / "web" / "electron" / "seed" / "config.json",
    ):
        if candidate.is_file():
            return candidate
    return None


def ensure_config() -> int:
    """Fill in whatever the live config is missing. Additive only.

    A config deleted by hand and then saved came back as a file holding just the
    `panel` block: every other key was gone, including the brand name and the
    channel budget, and nothing ever put them back because the file existed.
    The panel now heals itself at startup the same way it repairs interrupted
    runs - seed what is absent, never overwrite what the operator set.
    """
    seed_path = seed_config_path()
    if seed_path is None:
        return 0
    try:
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(seed, dict):
        return 0
    live = read_cfg()
    if not isinstance(live, dict):
        live = {}
    filled = 0
    for key, value in seed.items():
        if key in live:
            continue
        live[key] = value
        filled += 1
    if not filled:
        return 0
    if write_cfg(live):
        log(f"[config] filled {filled} missing key(s) from the shipped defaults", "warn")
        return filled
    return 0


def child_cmd(script: str) -> list[str]:
    """How to invoke a pipeline script.

    Frozen builds ship each entry point as its own exe beside the server, so a
    packaged app needs no Python on the target. Dev runs use the interpreter
    that is running the server.
    """
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).parent / (Path(script).stem + ".exe")
        if exe.is_file():
            return [str(exe)]
    return [sys.executable, "-u", str(TOOLS / script)]


def read_cfg() -> dict:
    """The live config, with the two blocks callers index into guaranteed dicts.

    A hand-edited config holding `"omega": "fast"` parsed fine and then raised
    on the first save (`'str' object does not support item assignment`) and
    again when the loop asked `omega.get("channels")` — a 500 from a file the
    panel had already read once. Every route reads through here, so the shape
    is repaired once, at the door, instead of in each caller.
    """
    cfg = deploy.read_config(config_path())
    if not isinstance(cfg, dict):
        cfg = {}
    if not isinstance(cfg.get("omega"), dict):
        cfg["omega"] = {}
    if not isinstance(cfg.get("bots"), list):
        cfg["bots"] = []
    return cfg


# ---------------------------------------------------------------------------
# content — the words, the pictures, the webhooks
# ---------------------------------------------------------------------------
CONTENT_MAX_MESSAGES = 50
CONTENT_MAX_CHARS = 1900
CONTENT_MAX_MEDIA = 25
MEDIA_MAX_BYTES = 8 * 1024 * 1024
MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif",
    ".mp4", ".mov", ".webm",
    ".mp3", ".ogg", ".wav",
}
MEDIA_NAME = re.compile(r"[^A-Za-z0-9._ -]+")
CONTENT_MESSAGES = ("channel_messages", "webhook_messages")
# Brand fields the panel writes straight into config.json: the guild name and
# the "about" text, plus the three image paths omega reads on a rebrand. Each
# has the limit the Discord field itself has, so the panel cannot save a value
# the API would truncate.
BRAND_TEXT = ("server_name", "server_description")
BRAND_TEXT_LIMIT = {"server_name": 100, "server_description": 300}
BRAND_PATHS = ("server_icon_path", "server_banner_path", "server_splash_path")
BRAND_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
# Discord refuses a guild image over 8 MiB, and base64 inflates the payload by a
# third, so the gate is on the file itself, not the encoded string.
BRAND_ASSET_LIMIT = 8 << 20
# field name Discord expects -> config key the panel saves the path into
BRAND_ASSETS = {
    "icon": "server_icon_path",
    "banner": "server_banner_path",
    "splash": "server_splash_path",
}


def media_dir() -> Path:
    """Uploads live beside the config, so the engine finds them without a path."""
    return state_home() / "media"


def clean_messages(value) -> list[str] | None:
    """A message pool, or None when the caller sent something that is not one."""
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        out.append(text[:CONTENT_MAX_CHARS])
        if len(out) >= CONTENT_MAX_MESSAGES:
            break
    return out


def safe_media_name(name) -> str | None:
    """A filename that cannot escape the media directory or the whitelist."""
    base = Path(str(name or "")).name
    cleaned = MEDIA_NAME.sub("_", base).strip(" .")
    if not cleaned or Path(cleaned).suffix.lower() not in MEDIA_EXTS:
        return None
    return cleaned[:100]


def clean_media_refs(value) -> list[str] | None:
    """https URLs, or bare filenames that resolve inside the media directory."""
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        ref = item.strip()[:500]
        if not ref:
            continue
        if "://" in ref and not ref.lower().startswith(("http://", "https://")):
            continue
        if "://" not in ref and safe_media_name(ref) != ref:
            # A bare ref must be exactly a file in the media dir; anything else
            # (a Windows path, a traversal) is dropped rather than resolved.
            continue
        if ref not in out:
            out.append(ref)
        if len(out) >= CONTENT_MAX_MEDIA:
            break
    return out


def media_files() -> list[dict]:
    folder = media_dir()
    if not folder.is_dir():
        return []
    rows: list[dict] = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in MEDIA_EXTS:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        rows.append({"name": path.name, "size": size})
    return rows


def store_media_file(folder: Path, name: str, data: bytes) -> str:
    """Write one pooled file in place; return "" or the reason it failed.

    The write goes to ``<name>.part`` and is renamed over the target, so a
    reader never sees half a file. The rename can fail on Windows — the target
    open in a preview player, the folder read-only, the disk full — and the
    ``.part`` used to be left behind, invisible to ``media_files()`` and
    over-counted by every "how much disk is this pool using" answer. Whatever
    happens, the temp file does not survive a failure.
    """
    temp = folder / (name + ".part")
    try:
        temp.write_bytes(data)
        os.replace(temp, folder / name)
        return ""
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return exc.strerror or str(exc) or type(exc).__name__


def content_snapshot(cfg: dict | None = None) -> dict:
    cfg = cfg if isinstance(cfg, dict) else read_cfg()
    omega = cfg.get("omega") if isinstance(cfg.get("omega"), dict) else {}
    messages = {
        key: clean_messages(cfg.get(key)) or [] for key in CONTENT_MESSAGES
    }
    return {
        "channel_messages": messages["channel_messages"],
        "webhook_messages": messages["webhook_messages"],
        "media": clean_media_refs(cfg.get("media")) or [],
        "attach_every": max(0, min(_int_or(omega.get("attach_every")), 100)),
        "webhook_name": str(cfg.get("webhook_name") or "").strip()[:80],
        "webhook_avatar": str(cfg.get("webhook_avatar") or "").strip()[:400],
        "keep_branding": bool(cfg.get("keep_branding")),
        "brand": {
            **{
                key: str(cfg.get(key) or "").strip()[:BRAND_TEXT_LIMIT[key]]
                for key in BRAND_TEXT
            },
            **{
                key: str(cfg.get(key) or "").strip()[:400]
                for key in BRAND_PATHS
            },
        },
        "files": media_files(),
        "limits": {
            "messages": CONTENT_MAX_MESSAGES,
            "chars": CONTENT_MAX_CHARS,
            "media": CONTENT_MAX_MEDIA,
            "bytes": MEDIA_MAX_BYTES,
        },
    }


async def api_content(request: web.Request) -> web.Response:
    body = await request_body(request)
    body = body or {}
    cfg = read_cfg()
    omega = cfg.setdefault("omega", {})
    if not isinstance(omega, dict):
        omega = cfg["omega"] = {}
    saved: dict = {}
    if "channel_messages" in body or "webhook_messages" in body:
        for key in CONTENT_MESSAGES:
            if key not in body:
                continue
            cleaned = clean_messages(body[key])
            if cleaned is None:
                return web.json_response(
                    {"ok": False, "error": f"{key} must be a list of strings"}, status=400
                )
            cfg[key] = cleaned
            saved[key] = cleaned
    if "media" in body:
        cleaned = clean_media_refs(body["media"])
        # A non-empty list that cleans to nothing is a typo, not "clear the
        # pool": saving [] would quietly throw away every reference the caller
        # sent and report success for it.
        if cleaned is None or (not cleaned and body["media"]):
            return web.json_response(
                {"ok": False, "error": "media must be a list of URLs or filenames"}, status=400
            )
        cfg["media"] = cleaned
        saved["media"] = cleaned
    if "webhook_name" in body:
        value = str(body.get("webhook_name") or "").strip()[:80]
        cfg["webhook_name"] = value
        saved["webhook_name"] = value
    if "webhook_avatar" in body:
        value = str(body.get("webhook_avatar") or "").strip()[:400]
        if value and not value.startswith(("https://", "http://")):
            return web.json_response(
                {"ok": False, "error": "webhook_avatar must be an http(s) URL — Discord does not take a path"},
                status=400)
        cfg["webhook_avatar"] = value
        saved["webhook_avatar"] = value
    if "keep_branding" in body:
        value = _flag(body, "keep_branding")
        if value is None:
            return web.json_response(
                {"ok": False, "error": "keep_branding must be true or false"}, status=400)
        cfg["keep_branding"] = value
        saved["keep_branding"] = value
    if "attach_every" in body:
        try:
            every = max(0, min(int(body["attach_every"]), 100))
        except BAD_NUMBER:
            return web.json_response(
                {"ok": False, "error": "attach_every must be a number 0-100"}, status=400
            )
        omega["attach_every"] = every
        saved["attach_every"] = every
    if "brand" in body:
        brand = body.get("brand")
        if not isinstance(brand, dict):
            return web.json_response({"ok": False, "error": "brand must be an object"}, status=400)
        for key in BRAND_TEXT:
            if key not in brand:
                continue
            value = str(brand.get(key) or "").strip()[:BRAND_TEXT_LIMIT[key]]
            cfg[key] = value
            saved[key] = value
        for key in BRAND_PATHS:
            if key not in brand:
                continue
            value = str(brand.get(key) or "").strip()[:400]
            if value:
                suffix = Path(value).suffix.lower()
                if suffix not in BRAND_IMAGE_EXT:
                    return web.json_response(
                        {"ok": False, "error": f"{key} must be a png, jpg, gif or webp"},
                        status=400,
                    )
            cfg[key] = value
            saved[key] = value
    if not saved:
        return web.json_response({"ok": False, "error": "nothing to save"}, status=400)
    try:
        atomic_write_json(config_path(), cfg)
    except OSError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    log("[api] content saved")
    return web.json_response({"ok": True, "saved": saved, "content": content_snapshot(cfg)})


def brand_text_payload(cfg: dict) -> dict[str, str]:
    """The text fields a brand apply sends, and the blank description rule.

    A name cannot be empty, so a blank name is simply not sent. A description
    can, and a cleared about text has to reach Discord as a clear — omitting
    it would leave the old text in place with the panel showing nothing.
    """
    payload: dict[str, str] = {}
    for key in BRAND_TEXT:
        value = str(cfg.get(key) or "").strip()[: BRAND_TEXT_LIMIT[key]]
        field = "name" if key == "server_name" else "description"
        if key == "server_description" and key in cfg:
            payload[field] = value
        elif value:
            payload[field] = value
    return payload


def split_text_payload(payload: dict[str, str]) -> dict[str, str]:
    """The fields a guild PATCH can send while the image bucket is closed."""
    return {key: value for key, value in payload.items() if key in ("name", "description")}


def guild_param(value: object) -> str:
    """A guild id from a JSON body or a query string, or "" for anything else.

    `str([])` is `"[]"` and `str({})` is `"{}"` — both truthy — so a typo'd field
    used to travel to Discord as an id. Worse, `[] or ""` reads as *absent*,
    which made a brand call fall back to whatever server the panel picked last:
    a junk body edited a live guild instead of being refused.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def brand_guild_id(body: dict, cfg: dict) -> str:
    """The guild a brand call is about: what the caller picked, or the panel's last pick.

    A `guild` key that is present but unusable answers "" — it must not fall back
    to the remembered server, or a junk body edits a live guild.
    """
    if "guild" in body:
        return guild_param(body.get("guild"))
    return str(deploy.read_panel(config_path()).get("last_guild") or "").strip()


def brand_icon_path(cfg: dict) -> Path | None:
    """The file omega.py would upload as the guild icon, or None if there is none.

    Same three sources and the same relative-path rule as ``api_brand``: the
    configured path wins, then the two bundled names ``load_guild_icon`` falls
    back to. A path that does not resolve to a file is not an icon.
    """
    raw = str(cfg.get("server_icon_path") or "").strip()
    if raw:
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = (ROOT / raw).resolve()
        if target.is_file():
            return target
    for name in ("custom_icon.png", "nuke_bot.png"):
        candidate = FUNCTIONS / name
        if candidate.is_file():
            return candidate
    return None


def brand_expectations(cfg: dict) -> tuple[bool, bool]:
    """Whether a run against this config can actually land an icon and topics.

    verify.py fails a cycle on ``no guild icon`` / ``no channel topics``, and the
    autopilot retries whatever failed. Expecting something the config cannot
    produce turns every cycle into a failure that heals into the same failure —
    the live probe burned its whole retry budget on a guild with no icon and no
    icon source. Ask what this config can land, not what a healthy guild has.
    """
    # keep_branding leaves the icon exactly as it is, so the run makes no claim
    # about one and a missing icon must not fail it.
    icon = False if cfg.get("keep_branding") else brand_icon_path(cfg) is not None
    topics = bool(str(cfg.get("channel_topic") or "").strip())
    return icon, topics


def brand_fields(payload: dict, now: dict, read_ok: bool, skipped: dict) -> dict[str, str]:
    """Per-field verdict for a brand push. Pure, so the panel's words are testable.

    `read_ok` false means the PATCH was accepted and the read-back was not: every
    field reads "sent, not read back" rather than "dropped", because a guess that
    a field failed makes the operator send it again.
    """
    fields: dict[str, str] = {}
    for field in payload:
        if not read_ok:
            fields[field] = "sent, not read back"
        elif field == "name":
            fields[field] = "landed" if now.get("name") == payload["name"] else "dropped"
        elif field == "description":
            fields[field] = ("landed" if (now.get("description") or "") == payload["description"]
                             else "dropped")
        else:
            fields[field] = "landed" if now.get(field) else "dropped"
    for field, why in skipped.items():
        fields[field] = f"skipped ({why})"
    return fields


def settings_fields(wanted: dict, live: dict) -> dict[str, str]:
    """Per-key verdict for a guild-settings push.

    A key Discord does not send back is not a refusal - it is an answer we
    cannot hear. Saying "dropped" there would be a guess dressed as a verdict.
    """
    fields: dict[str, str] = {}
    for key, value in wanted.items():
        if key not in live:
            fields[key] = "not reported"
        else:
            fields[key] = "landed" if live.get(key) == value else "dropped"
    return fields


async def api_brand_pull(request: web.Request) -> web.Response:
    """Read the live guild so the Brand section can start from the truth.

    The saved config is what a run will send; this is what Discord holds right
    now. Name and about text come back as text the fields can take. The images
    come back as hashes, because Discord hosts them — there is no local path to
    hand back, so the panel reports what is live instead of pretending to fill
    a path it does not have.
    """
    cfg = read_cfg()
    bot = _first_bot(cfg)
    if bot is None:
        return web.json_response({"ok": False, "error": "no bot token in the config"}, status=400)
    guild_id = guild_param(request.query.get("guild"))
    if not guild_id:
        guild_id = brand_guild_id({}, cfg)
    if not guild_id:
        return web.json_response({"ok": False, "error": "pick a server first"}, status=400)
    if not guild_id_ok(guild_id):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)

    import aiohttp  # imported here so the module stays light for the offline suites

    headers = {"Authorization": f"Bot {str(bot.get('token')).strip()}"}
    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as session:
            read_status, live = await discord_get(session, f"https://discord.com/api/v10/guilds/{guild_id}")
    except aiohttp.ClientError as exc:
        return web.json_response({"ok": False, "error": f"could not reach Discord: {exc}"}, status=502)
    if not isinstance(live, dict):
        live = {}
    text = ""
    if read_status == 404:
        return web.json_response({"ok": False, "error": "the bot is not in that server"}, status=404)
    if read_status >= 400:
        reason = str(live.get("message") or "") or f"HTTP {read_status}"
        return web.json_response({"ok": False, "error": reason[:200]}, status=502)

    images = {field: live.get(field) for field in BRAND_ASSETS}
    held = [field for field, value in images.items() if value]
    line = f"pulled {live.get('name') or 'unnamed'} · " + (
        ", ".join(held) + " set" if held else "no images set")
    log(f"[brand] pulled {guild_id}: {line}")
    return web.json_response({
        "ok": True,
        "line": line,
        "guild": {"id": guild_id, "name": live.get("name") or "",
                  "description": live.get("description") or "",
                  "premium_tier": live.get("premium_tier") or 0},
        "images": images,
    })


async def api_brand(request: web.Request) -> web.Response:
    """Push the Brand section at a live guild and report, per field, what stuck.

    Discord PATCH accepts name, description and the three images in one body,
    but it drops what the guild cannot hold instead of refusing: a banner on a
    tier-0 guild comes back 200 with no banner. So the answer is a read-back,
    not a status code — every field is compared against what the API returns.
    """
    body = await request_body(request)
    body = body or {}
    cfg = read_cfg()
    bot = _first_bot(cfg)
    if bot is None:
        return web.json_response({"ok": False, "error": "no bot token in the config"}, status=400)

    guild_id = brand_guild_id(body, cfg)
    if not guild_id:
        if "guild" in body and not guild_param(body.get("guild")):
            return web.json_response(
                {"ok": False, "error": "that server id is not a discord id"}, status=400)
        return web.json_response({"ok": False, "error": "pick a server first"}, status=400)
    if not guild_id_ok(guild_id):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)

    payload: dict[str, str] = brand_text_payload(cfg)
    skipped: dict[str, str] = {}
    for field, key in BRAND_ASSETS.items():
        raw = str(cfg.get(key) or "").strip()
        if not raw:
            continue
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = (ROOT / raw).resolve()
        if not target.is_file():
            skipped[field] = "file not found"
            continue
        if target.suffix.lower() not in BRAND_IMAGE_EXT:
            return web.json_response(
                {"ok": False, "error": f"{key} must be a png, jpg, gif or webp"}, status=400)
        try:
            if target.stat().st_size > BRAND_ASSET_LIMIT:
                skipped[field] = "larger than 8 MiB"
                continue
            blob = target.read_bytes()
        except OSError as exc:
            skipped[field] = f"unreadable: {exc.strerror or exc}"
            continue
        mime = MIME_BY_EXT.get(target.suffix.lower(), "image/png")
        payload[field] = f"data:{mime};base64,{base64.b64encode(blob).decode()}"

    if not payload:
        return web.json_response(
            {"ok": False, "error": "nothing to apply — save a name, an about text or an image first"},
            status=400)

    import aiohttp  # imported here so the module stays light for the offline suites

    api = "https://discord.com/api/v10"
    headers = {"Authorization": f"Bot {str(bot.get('token')).strip()}"}
    timeout = aiohttp.ClientTimeout(total=45)
    throttled = 0.0
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as session:
            async with session.patch(f"{api}/guilds/{guild_id}", json=payload) as res:
                status = res.status
                text = await res.text()
            if status == 429:
                throttled = _retry_wait(text)
                # The image bucket is separate from the guild bucket and closes
                # for minutes after a few icon changes. Text is not worth
                # throwing away over it: send the text, report the images as
                # rate limited with the number of seconds to wait.
                text_only = split_text_payload(payload)
                if not text_only:
                    return web.json_response(
                        {"ok": False, "retry_after": throttled,
                         "error": f"rate limited — the image bucket is tight, try again in {throttled:.0f}s"},
                        status=429)
                async with session.patch(f"{api}/guilds/{guild_id}", json=text_only) as res:
                    status = res.status
                    text = await res.text()
                if status >= 400:
                    return web.json_response(
                        {"ok": False, "retry_after": throttled,
                         "error": f"rate limited — try again in {throttled:.0f}s"}, status=429)
                for field in list(payload):
                    if field not in text_only:
                        skipped[field] = f"rate limited, retry in {throttled:.0f}s"
                payload = text_only
            if status >= 400:
                reason = text
                try:
                    reason = json.loads(text).get("message") or text
                except json.JSONDecodeError:
                    pass
                return web.json_response(
                    {"ok": False, "error": f"Discord refused the edit: {reason[:200]}"},
                    status=403 if status == 403 else 502)
            read_status, now = await discord_get(session, f"{api}/guilds/{guild_id}")
    except aiohttp.ClientError as exc:
        return web.json_response({"ok": False, "error": f"could not reach Discord: {exc}"}, status=502)

    # The edit went out. Whether it landed is a second question, and a 429 on
    # that second question used to answer "dropped" for every field - telling
    # the operator their brand change failed when Discord had just taken it.
    read_ok = read_status == 200 and isinstance(now, dict) and bool(now)
    if not isinstance(now, dict):
        now = {}
    fields = brand_fields(payload, now, read_ok, skipped)

    landed = [name for name, verdict in fields.items() if verdict == "landed"]
    dropped = [name for name, verdict in fields.items() if verdict.startswith("dropped")]
    unread = [name for name, verdict in fields.items() if verdict == "sent, not read back"]
    parts = []
    if landed:
        parts.append(" + ".join(landed) + " landed")
    if unread:
        parts.append(" + ".join(unread) + f" sent, not read back (HTTP {read_status})")
    if dropped:
        gated = [name for name in dropped if name in ("banner", "splash")]
        plain = [name for name in dropped if name not in ("banner", "splash")]
        if plain:
            parts.append(" + ".join(plain) + " dropped")
        if gated:
            # Name the tier, not just the wall: a banner needs tier 2 and a
            # splash tier 1, so "tier 0/2" tells Olivia how far the guild is.
            tier = now.get("premium_tier")
            need = 2 if "banner" in gated else 1
            suffix = f" (tier {tier}/{need})" if isinstance(tier, int) else ""
            parts.append(" + ".join(gated) + f" needs boosts{suffix}")
    for field, why in skipped.items():
        parts.append(f"{field} {why}")
    line = " · ".join(parts) or "nothing applied"
    log(f"[brand] {guild_id}: {line}")
    return web.json_response({
        "ok": True,
        "line": line,
        "fields": fields,
        "guild": {"id": guild_id, "name": now.get("name"), "icon": now.get("icon"),
                  "description": now.get("description") or "",
                  "banner": now.get("banner"), "splash": now.get("splash"),
                  "premium_tier": now.get("premium_tier")},
    })


GUILD_SWITCH_LIMITS = {
    "verification_level": (0, 4),
    "explicit_content_filter": (0, 2),
    "default_notifications": (0, 1),
}
GUILD_AFK_CHOICES = (60, 300, 900, 1800, 3600)
GUILD_LOCALE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")
# Discord ids are snowflakes: 17-20 digits today, allow a little slack.
GUILD_ID = re.compile(r"^[0-9]{15,21}$")


def guild_id_ok(value: str) -> bool:
    """A plausible snowflake, or something Discord would only answer 404 to.

    Before this, ``GET /api/settings/guild?guild=abc`` spent a real API call to
    learn what a regex already knows — and the read-back that followed reported
    ``ok: true``, "read only", for a server that does not exist.
    """
    return bool(GUILD_ID.match(str(value or "")))


def clean_guild_settings(body: dict) -> tuple[dict, str]:
    """Validate the handful of guild switches a panel may edit.

    Discord's own limits, enforced here so a bad value is a 400 with a reason
    instead of a PATCH that comes back 400 without naming the field.
    """
    if not isinstance(body, dict):
        return {}, "settings must be an object"
    out: dict[str, object] = {}
    for key, (low, high) in GUILD_SWITCH_LIMITS.items():
        if key not in body:
            continue
        try:
            value = int(body[key])
        except BAD_NUMBER:
            return {}, f"{key} must be a number"
        if not low <= value <= high:
            return {}, f"{key} must be {low}-{high}"
        out[key] = value
    if "afk_timeout" in body:
        try:
            afk = int(body["afk_timeout"])
        except BAD_NUMBER:
            return {}, "afk_timeout must be a number"
        if afk not in GUILD_AFK_CHOICES:
            return {}, "afk_timeout must be one of " + ", ".join(map(str, GUILD_AFK_CHOICES))
        out["afk_timeout"] = afk
    if "preferred_locale" in body:
        locale = str(body["preferred_locale"] or "").strip()[:20]
        if not GUILD_LOCALE.match(locale):
            return {}, "preferred_locale must look like en-US"
        out["preferred_locale"] = locale
    return out, ""


async def api_guild_settings(request: web.Request) -> web.Response:
    """Read or set the switches every guild has: verification, filter, afk, locale.

    Same rule as the brand apply — the answer is the guild read back after the
    PATCH, not the status code. The live pass found Discord answering 200 for
    edits it quietly ignored, and a panel that shows the value it asked for
    instead of the value the guild holds is a panel that lies.
    """
    cfg = read_cfg()
    bot = _first_bot(cfg)
    if bot is None:
        return web.json_response({"ok": False, "error": "no bot token in the config"}, status=400)

    body: dict = await request_body(request) if request.method == "POST" else {}
    guild_id = brand_guild_id(body, cfg)
    if request.method == "GET":
        guild_id = str(request.query.get("guild") or "").strip() or guild_id
    if not guild_id:
        return web.json_response({"ok": False, "error": "pick a server first"}, status=400)
    if not guild_id_ok(guild_id):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)

    wanted: dict[str, object] = {}
    if request.method == "POST":
        wanted, problem = clean_guild_settings(body.get("settings"))
        if problem:
            return web.json_response({"ok": False, "error": problem}, status=400)
        if not wanted:
            return web.json_response({"ok": False, "error": "nothing to change"}, status=400)

    import aiohttp  # imported here so the module stays light for the offline suites

    api = "https://discord.com/api/v10"
    headers = {"Authorization": f"Bot {str(bot.get('token')).strip()}"}
    timeout = aiohttp.ClientTimeout(total=30)
    read_status = 0
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as session:
            if wanted:
                async with session.patch(f"{api}/guilds/{guild_id}", json=wanted) as res:
                    status = res.status
                    text = await res.text()
                if status == 429:
                    wait = _retry_wait(text)
                    return web.json_response(
                        {"ok": False, "retry_after": wait,
                         "error": f"rate limited — try again in {wait:.0f}s"}, status=429)
                if status >= 400:
                    reason = text
                    try:
                        reason = json.loads(text).get("message") or text
                    except json.JSONDecodeError:
                        pass
                    # A 400 from Discord is a validation refusal (a community
                    # guild will not take filter "disabled"), so the panel shows
                    # the same 400 instead of blaming the gateway with a 502.
                    mirror = status if status in (400, 403, 429) else 502
                    return web.json_response(
                        {"ok": False, "error": f"Discord refused the edit: {reason[:200]}"},
                        status=mirror)
            read_status, live = await discord_get(session, f"{api}/guilds/{guild_id}")
    except aiohttp.ClientError as exc:
        return web.json_response({"ok": False, "error": f"could not reach Discord: {exc}"}, status=502)

    if not isinstance(live, dict):
        live = {}
    if read_status == 404:
        # The honest answer, and the one the panel can act on. The old shape
        # fell through with an empty body and reported ok:true "read only",
        # which reads like a server with no switches rather than a server no
        # bot in the fleet can see.
        return web.json_response(
            {"ok": False, "error": "no bot in the fleet can see that server"}, status=404)
    if read_status and read_status != 200:
        if not wanted:
            return web.json_response(
                {"ok": False, "error": f"Discord answered {read_status} reading the server"},
                status=502)
        # The patch was accepted; only the read-back failed. "Discord answered
        # 429 reading the server" reads like the change failed, and the operator
        # re-sends a change that already landed.
        line = f"{' + '.join(wanted)} sent, not read back (HTTP {read_status})"
        log(f"[settings] {guild_id}: {line}", "warn")
        return web.json_response({
            "ok": True,
            "line": line,
            "fields": {key: "sent, not read back" for key in wanted},
            "guild": {"id": guild_id, "name": ""},
        })

    keys = list(GUILD_SWITCH_LIMITS) + ["afk_timeout", "preferred_locale"]
    settings = {key: live.get(key) for key in keys}
    fields = settings_fields(wanted, live)
    landed = [key for key, verdict in fields.items() if verdict == "landed"]
    dropped = [key for key, verdict in fields.items() if verdict == "dropped"]
    silent = [key for key, verdict in fields.items() if verdict == "not reported"]
    parts = []
    if landed:
        parts.append(" + ".join(landed) + " landed")
    if dropped:
        parts.append(" + ".join(dropped) + " dropped")
    if silent:
        parts.append(" + ".join(silent) + " not in the read-back")
    line = " · ".join(parts) or "read only"
    if wanted:
        log(f"[settings] {guild_id}: {line}")
    return web.json_response({
        "ok": True,
        "line": line,
        "fields": fields,
        "guild": {"id": guild_id, "name": live.get("name") or ""},
        "settings": settings,
    })


async def api_media(request: web.Request) -> web.Response:
    if request.method == "GET":
        refs = clean_media_refs(read_cfg().get("media")) or []
        return web.json_response({"ok": True, "files": media_files(), "refs": refs})
    if request.method == "DELETE":
        name = safe_media_name(request.query.get("name") or "")
        if not name:
            return web.json_response({"ok": False, "error": "not a media filename"}, status=400)
        path = media_dir() / name
        if not path.is_file():
            return web.json_response({"ok": False, "error": "no such file"}, status=404)
        try:
            path.unlink()
        except FileNotFoundError:
            # Another click, or a delete that already landed: the file is gone,
            # which is what the caller asked for.
            return web.json_response({"ok": False, "error": "no such file"}, status=404)
        except OSError as exc:
            # Windows refuses to unlink a file another program has open — the
            # preview player, an editor, a virus scanner mid-scan. That is a 409
            # the operator can act on, not a 500 with a traceback in the log.
            return web.json_response(
                {"ok": False,
                 "error": f"could not remove {name}: {exc.strerror or exc}"},
                status=409)
        log(f"[api] media removed: {name}")
        return web.json_response({"ok": True, "files": media_files()})
    # POST: raw bytes, name in the query string. The UI sends the file straight
    # from the picker, so there is no multipart parser to get wrong.
    name = safe_media_name(request.query.get("name") or "")
    if not name:
        return web.json_response(
            {"ok": False, "error": "name must end in " + ", ".join(sorted(MEDIA_EXTS))}, status=400
        )
    data = await request.read()
    if not data:
        return web.json_response({"ok": False, "error": "empty file"}, status=400)
    if len(data) > MEDIA_MAX_BYTES:
        return web.json_response(
            {"ok": False, "error": f"file is over {MEDIA_MAX_BYTES // (1024 * 1024)} MiB"}, status=413
        )
    folder = media_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return web.json_response(
            {"ok": False, "error": f"media folder: {exc.strerror or exc}"}, status=500)
    reason = store_media_file(folder, name, data)
    if reason:
        return web.json_response({"ok": False, "error": reason}, status=500)
    log(f"[api] media stored: {name} ({len(data) // 1024} KiB)")
    return web.json_response({"ok": True, "name": name, "size": len(data), "files": media_files()})


async def api_media_raw(request: web.Request) -> web.StreamResponse:
    """The bytes of one pooled file, for the chip thumbnails."""
    name = safe_media_name(request.query.get("name") or "")
    if not name:
        return web.json_response({"ok": False, "error": "not a media filename"}, status=400)
    path = media_dir() / name
    if not path.is_file():
        return web.json_response({"ok": False, "error": "no such file"}, status=404)
    return web.FileResponse(
        path,
        headers={
            "Cache-Control": "no-store",
            # A pooled file is served back with its whitelisted suffix, never
            # sniffed into something else by the browser.
            "X-Content-Type-Options": "nosniff",
        },
    )


def _first_bot(cfg: dict) -> dict | None:
    for bot in cfg.get("bots") or []:
        if isinstance(bot, dict) and str(bot.get("token") or "").strip():
            return bot
    return None


MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".avif": "image/avif", ".mp4": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
    ".wav": "audio/wav",
}


def preview_render(text: str) -> str:
    """Expand the same placeholders the engine does, for one preview message.

    A preview that shows a raw `{rand}` in Discord is a preview of the template,
    not of what a run sends, which is the whole point of the button.
    """
    now = time.time()
    stamp = time.localtime(now)
    return (
        str(text or "")
        .replace("{i}", "1")
        .replace("{n}", "2")
        .replace("{rand}", str(random.randint(1000, 9999)))
        .replace("{date}", time.strftime("%Y-%m-%d", stamp))
        .replace("{time}", time.strftime("%H:%M:%S", stamp))
        .replace("{unix}", str(int(now)))
    )


PREVIEW_RETRY_SECONDS = 5.0


async def discord_get(session, url: str) -> tuple[int, object]:
    """One GET, retried once inside a short rate-limit window.

    Discord answers 429 with `retry_after` in seconds. Every read route used to
    hand that straight to the panel as "HTTP 429", so a window a read-back had
    just opened made the whole panel look broken. One retry, capped, is the
    whole fix: a longer window is still reported rather than sat on.
    """
    import aiohttp

    status, payload = 0, None
    for attempt in range(2):
        async with session.get(url) as res:
            status = res.status
            try:
                payload = await res.json()
            except (ValueError, aiohttp.ContentTypeError):
                payload = None
        if status != 429 or attempt:
            return status, payload
        wait = PREVIEW_RETRY_SECONDS
        if isinstance(payload, dict):
            try:
                wait = max(0.2, min(float(payload.get("retry_after") or wait),
                                    PREVIEW_RETRY_SECONDS))
            except BAD_NUMBER:
                pass
        await asyncio.sleep(wait)
    return status, payload


def cached_guild() -> tuple[str, str] | None:
    """The first server in the last good inventory, or None.

    Preview with no guild in the body asks Discord for the same list the panel
    is already showing. When that call is rate-limited the inventory is still
    right there, one second old, so the preview goes out instead of a 502.
    """
    for row in ((STATE.get("data") or {}).get("guilds") or []):
        if isinstance(row, dict) and row.get("id"):
            return str(row["id"]), str(row.get("name") or "")
    return None


async def api_preview(request: web.Request) -> web.Response:
    """Send one message — with one pooled attachment — so the pool can be seen
    in Discord without running a nuke. Bot token, guild and channel come from
    the config; nothing here writes to it."""
    body = await request_body(request)
    body = body or {}
    # Validated before the token lookup: the flag is a property of the request,
    # not of the config, and a malformed request is refused before any session
    # exists.
    attach = _flag(body, "attach", True)
    if attach is None:
        return web.json_response(
            {"ok": False, "error": "attach must be true or false"}, status=400)
    cfg = read_cfg()
    bot = _first_bot(cfg)
    if bot is None:
        return web.json_response({"ok": False, "error": "no bot token in the config"}, status=400)

    pool = clean_messages(cfg.get("channel_messages")) or []
    text = str(body.get("message") or "").strip()[:CONTENT_MAX_CHARS]
    if not text:
        text = (pool[0] if pool else "preview from nukecord").replace("{i}", "1")
    text = preview_render(text)

    # The id is interpolated into a Discord URL, so a word here used to become a
    # real request (and a path like 1/../../users/@me a different endpoint).
    # Refuse before a session exists.
    wanted_guild = str(body.get("guild") or "").strip()
    if wanted_guild and not guild_id_ok(wanted_guild):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)

    refs = clean_media_refs(cfg.get("media")) or []
    want_file = attach and bool(refs)
    ref = refs[0] if want_file else ""

    import aiohttp  # imported here so the module stays light for the offline suites

    api = "https://discord.com/api/v10"
    headers = {"Authorization": f"Bot {str(bot.get('token')).strip()}"}
    timeout = aiohttp.ClientTimeout(total=25)

    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, trust_env=True) as session:
            guild_id = wanted_guild
            guild_name = ""
            if not guild_id:
                status, guilds = await discord_get(session, f"{api}/users/@me/guilds")
                if status != 200 or not isinstance(guilds, list):
                    cached = cached_guild()
                    if cached is None:
                        return web.json_response(
                            {"ok": False, "error": f"guild list refused: HTTP {status}"},
                            status=502)
                    guild_id, guild_name = cached
                    log(f"[api] preview: guild list refused (HTTP {status}), "
                        f"using the inventory already on screen", "warn")
                elif not guilds:
                    return web.json_response({"ok": False, "error": "the bot is in no guild"}, status=400)
                else:
                    first = guilds[0] if isinstance(guilds[0], dict) else {}
                    guild_id = str(first.get("id") or "")
                    guild_name = str(first.get("name") or "")

            status, channels = await discord_get(session, f"{api}/guilds/{guild_id}/channels")
            if status == 404:
                return web.json_response(
                    {"ok": False, "error": "the bot is not in that server"}, status=404)
            if status != 200 or not isinstance(channels, list):
                return web.json_response(
                    {"ok": False, "error": f"channel list refused: HTTP {status}"}, status=502)
            targets = [row for row in channels
                       if isinstance(row, dict) and row.get("type") == 0
                       and not str(row.get("name", "")).startswith("nuke-")]
            targets.sort(key=lambda row: (row.get("position") or 0, row.get("name") or ""))
            if not targets:
                targets = [row for row in channels if isinstance(row, dict) and row.get("type") == 0]
            if not targets:
                return web.json_response({"ok": False, "error": "no text channel to post in"}, status=400)
            channel = targets[0]

            data = aiohttp.FormData()
            data.add_field("content", text)
            attached = ""
            attachment_note = ""
            if ref:
                import media as media_engine  # the same loader the nuke uses

                loaded = await media_engine.load_ref(session, ref)
                if loaded is not None:
                    blob, name = loaded
                    data.add_field("files[0]", blob, filename=name,
                                   content_type=MIME_BY_EXT.get(Path(name).suffix.lower(),
                                                                "application/octet-stream"))
                    attached = name
                else:
                    # An empty attachment with no reason reads like the feature
                    # is broken. Say which ref failed to load instead.
                    attachment_note = f"{ref} could not be loaded — text only"
            elif not refs:
                attachment_note = "no media in the pool — text only"
            async with session.post(f"{api}/channels/{channel['id']}/messages", data=data) as res:
                payload = await res.json()
                if res.status not in (200, 201):
                    return web.json_response(
                        {"ok": False, "error": f"message refused: HTTP {res.status} "
                                               f"{str(payload.get('message') or '')[:120]}"},
                        status=502)
    except aiohttp.ClientError as exc:
        return web.json_response({"ok": False, "error": f"network: {type(exc).__name__}: {exc}"[:200]},
                                 status=502)

    log(f"[api] preview sent to #{channel.get('name')} (attachment: {attached or 'none'})")
    return web.json_response({
        "ok": True,
        "guild": guild_name or guild_id,
        "channel": f"#{channel.get('name')}",
        "message": str(payload.get("id") or ""),
        "attachment": attached,
        "attachment_note": attachment_note,
        "text": text,
    })


async def api_media_fetch(request: web.Request) -> web.Response:
    """Pull remote refs into the media folder so they stop depending on a host.

    The engine downloads a URL at send time anyway; this is for the case where
    the operator wants the bytes on disk — a link that may rot, or a file they
    want to see sitting in the pool as a real size.
    """
    body = await request_body(request)
    body = body or {}
    raw = body.get("urls") if isinstance(body.get("urls"), list) else [body.get("url")]
    wanted: list[str] = []
    for item in raw:
        ref = str(item or "").strip()
        if ref.lower().startswith(("http://", "https://")) and ref not in wanted:
            wanted.append(ref)
    if not wanted:
        return web.json_response({"ok": False, "error": "give one or more http(s) URLs"}, status=400)
    if len(wanted) > 10:
        return web.json_response({"ok": False, "error": "ten URLs per call"}, status=400)

    import aiohttp

    import media as media_engine

    folder = media_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return web.json_response(
            {"ok": False, "error": f"media folder: {exc.strerror or exc}"}, status=500)

    stored: list[dict] = []
    failed: list[dict] = []
    session_timeout = aiohttp.ClientTimeout(total=media_engine.TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=session_timeout, trust_env=True) as session:
            for ref in wanted:
                loaded = await media_engine.load_ref(session, ref)
                if loaded is None:
                    failed.append({"url": ref, "error": "refused or unreachable"})
                    continue
                blob, name = loaded
                safe = safe_media_name(name)
                if not safe:
                    failed.append({"url": ref, "error": "not a media extension"})
                    continue
                name = safe
                reason = store_media_file(folder, name, blob)
                if reason:
                    failed.append({"url": ref, "error": reason[:120]})
                    continue
                stored.append({"name": name, "size": len(blob), "url": ref})
    except aiohttp.ClientError as exc:
        return web.json_response(
            {"ok": False, "error": f"network: {type(exc).__name__}: {exc}"[:200]}, status=502)

    if stored:
        log(f"[api] media fetched: {', '.join(row['name'] for row in stored)}")
    return web.json_response({
        "ok": bool(stored),
        "stored": stored,
        "failed": failed,
        "files": media_files(),
        "error": "" if stored else "nothing usable in those URLs",
    }, status=200 if stored else 400)


def guild_row_members(guild: dict) -> int:
    """The member count a guild row sorts by, whatever Discord sent.

    ``approximate_member_count`` is a display number from a remote body. A
    string there used to be ``TypeError: bad operand type for unary -`` inside
    the sort, which is a 500 on ``/api/state`` — the whole panel, blanked by one
    member count.
    """
    try:
        return max(0, int(guild.get("approximate_member_count") or 0))
    except BAD_NUMBER:
        return 0


def guild_row_name(guild: dict, fallback: str) -> str:
    """The guild's display name as a string, or the id when it has none."""
    text = str(guild.get("name") or "").strip()
    return text or fallback


def _guild_rows(state: dict) -> list[dict]:
    """Flatten every guild the fleet can reach, with per-bot presence.

    Two sources, because a bot token is a first-class way in: an operator
    session sees the guilds it can manage, and a bot sees the guilds it has
    been invited to. Before this only the operator half existed, so a config
    with four bot tokens and no user session showed zero servers - and the
    Deploy view could not be used at all. A row keeps ``operator`` so the panel
    can say which half found it instead of pretending they are the same.
    """
    rows: dict[str, dict] = {}
    for record in (state.get("accounts") or {}).values():
        for guild in record.get("manageable") or []:
            gid = str(guild.get("id"))
            row = rows.setdefault(
                gid,
                {
                    "id": gid,
                    "name": guild_row_name(guild, gid),
                    "icon": guild.get("icon"),
                    "owner": bool(guild.get("owner")),
                    "members": guild_row_members(guild),
                    "operator": True,
                    "bots": {},
                },
            )
            row["operator"] = True
            if guild.get("approximate_member_count"):
                row["members"] = guild_row_members(guild)
    for key, bot in (state.get("bots") or {}).items():
        ids = bot.get("guild_ids") or set()
        for guild in bot.get("guilds") or []:
            gid = str(guild.get("id") or "")
            if not gid:
                continue
            row = rows.setdefault(
                gid,
                {
                    "id": gid,
                    "name": guild_row_name(guild, gid),
                    "icon": guild.get("icon"),
                    "owner": bool(guild.get("owner")),
                    "members": guild_row_members(guild),
                    "operator": False,
                    "bots": {},
                },
            )
            if not row.get("name") or row["name"] == gid:
                row["name"] = guild_row_name(guild, row["name"])
            if not row.get("icon"):
                row["icon"] = guild.get("icon")
        for gid, row in rows.items():
            row["bots"][key] = gid in ids
    return sorted(rows.values(), key=lambda row: (-row["members"], str(row["name"]).lower()))


def _live_panel(panel: dict, roster: list[dict]) -> dict:
    """Drop selection entries the fleet no longer has.

    The panel block outlives bot edits, so removing a bot from config.json
    leaves its key behind and it comes back as a tick for something that does
    not exist. An empty roster means the config could not be read, not that the
    fleet is empty, so it is left untouched rather than clearing the selection.
    """
    if not roster:
        return panel
    keys = {bot["key"] for bot in roster}
    panel["selected"] = [str(key) for key in panel.get("selected") or [] if str(key) in keys]
    return panel


def build_state(state: dict) -> dict:
    cfg = read_cfg()
    roster = deploy.bot_roster(cfg)
    panel = _live_panel(deploy.read_panel(config_path()), roster)
    bots = []
    for bot in roster:
        live = (state.get("bots") or {}).get(bot["key"]) or {}
        bots.append(
            {
                "key": bot["key"],
                "name": bot["name"],
                "app_id": bot["app_id"],
                "ok": bool(live.get("ok")),
                "error": live.get("error") or "",
                "guilds": len(live.get("guild_ids") or ()),
                "avatar": deploy.avatar_url(live.get("me") or {}) if live.get("me") else None,
            }
        )
    accounts = []
    for token, record in (state.get("accounts") or {}).items():
        accounts.append(
            {
                "token": token,
                "masked": deploy.mask(token),
                "label": record.get("label") or "account",
                "source": record.get("source") or "",
                "ok": bool(record.get("ok")),
                "error": record.get("error") or "",
                "guilds": len(record.get("guilds") or []),
                "manageable": len(record.get("manageable") or []),
                "avatar": deploy.avatar_url(record.get("me") or {}) if record.get("me") else None,
                "id": (record.get("me") or {}).get("id") or "",
            }
        )
    omega = cfg.get("omega") or {}
    return {
        "panel": panel,
        "accounts": accounts,
        "bots": bots,
        "guilds": _guild_rows(state),
        "config_path": str(config_path()),
        # What the engine will actually run, not what the file happens to hold.
        # omega._int() clamps every one of these at load, so reporting the raw
        # value here would let the panel show a budget the run never uses.
        "omega": {
            "channels": clamp_or("channels", omega.get("channels")),
            "messages_per_channel": clamp_or("messages_per_channel", omega.get("messages_per_channel")),
            "channel_concurrency": clamp_or("channel_concurrency", omega.get("channel_concurrency")),
            "phases": clean_phases(omega.get("phases")),
            # Which of SPEED_PRESETS the modules will read. get_speed_preset()
            # falls back to "fast" on anything unknown, so report that instead of
            # echoing a value the engine would ignore.
            "speed_preset": str(cfg.get("speed_preset") or "").lower()
            if str(cfg.get("speed_preset") or "").lower() in SPEED_PRESETS
            else "fast",
        },
        # The message pools, the media refs and how often a file rides along.
        # Read through content_snapshot so the panel and the engine clean the
        # same way (blank lines dropped, chars capped, refs whitelisted).
        "content": content_snapshot(cfg),
        "hydrated_at": STATE["at"],
    }


async def hydrate(force: bool = False) -> dict:
    async with STATE_LOCK:
        if STATE["data"] and not force:
            return build_state(STATE["data"])
        STATE["busy"] = True
        log("[api] hydrating fleet…")
        try:
            data = await deploy.hydrate(read_cfg(), config_path())
            STATE["data"] = data
            STATE["at"] = time.time()
        except Exception as exc:  # noqa: BLE001 - a dead token is not a dead server
            log(f"[api] hydrate failed: {type(exc).__name__}: {exc}", "bad")
            if not STATE["data"]:
                raise
        finally:
            STATE["busy"] = False
        log("[api] inventory ready")
        return build_state(STATE["data"])


# ---------------------------------------------------------------------------
# child processes
# ---------------------------------------------------------------------------
RUN: dict = {"proc": None, "kind": "", "started": 0.0, "cmd": [], "argv": [], "row": None,
             "stopped": False}
# One identity per row, even when two rows are opened in the same millisecond.
RUN_SEQ = itertools.count(1)
# child_alive() is read, then process creation awaits. Two requests that arrive
# in the same tick both passed the check, the second overwrote RUN, and the
# first child kept nuking with nothing tracking it and nothing able to stop it.
SPAWN_LOCK = asyncio.Lock()
METRICS: dict = {"msg_s": 0.0, "pings": 0, "bans": 0, "rps": 48.0, "phase": "", "bot": ""}

# ---------------------------------------------------------------------------
# run history — what the last N runs were, and how they ended
# ---------------------------------------------------------------------------
HISTORY_LIMIT = 50


def history_path() -> Path:
    # Beside the config, not in TEMP: the operator asked what the last runs
    # were after a restart, and a temp sweep would take the answer with it.
    return state_home() / "runs.json"


def read_history() -> list[dict]:
    target = history_path()
    if not target.is_file():
        return []
    try:
        rows = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict)][-HISTORY_LIMIT:]


def write_history(rows: list[dict]) -> None:
    target = history_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, rows[-HISTORY_LIMIT:])
    except OSError as exc:
        log(f"[history] could not save: {exc}", "warn")


def open_run(argv: list[str], kind: str) -> dict:
    """The row a run starts as. Kept in RUN so pump can finish it."""
    guild = _auto_verify_guild(argv)
    row = {
        # A millisecond clock is not enough: two rows opened in the same tick
        # share an id, and close_run would then stamp the wrong one. The
        # counter is what makes the id an identity.
        "id": f"{int(time.time() * 1000)}-{os.getpid()}-{next(RUN_SEQ)}",
        "kind": kind,
        "argv": [Path(part).name if index == 0 else part for index, part in enumerate(argv)],
        "started": time.time(),
        "ended": 0.0,
        "code": None,
        "guild": guild,
        "dry_run": "--dry-run" in argv,
        "bots": next((argv[i + 1] for i, a in enumerate(argv) if a == "--bots"), ""),
        "pings": 0,
        "bans": 0,
        # A stop is an ending the operator asked for. It rides on the row so the
        # panel can say "stopped" instead of painting a chosen exit as a crash.
        "stopped": False,
    }
    rows = read_history() + [row]
    write_history(rows)
    return row


def compact_facts(result: dict) -> dict:
    """The numbers behind a verdict, in the shape a history row stores.

    verify.py's report also carries role names and a topic sample; keeping those
    on every row would grow runs.json without bound, and the panel renders only
    these six.
    """
    facts = result.get("facts") or {}
    return {
        "channels": int(facts.get("channels") or 0),
        "text_channels": int(facts.get("text_channels") or 0),
        "roles": int(facts.get("roles") or 0),
        "topics": int(facts.get("topics") or 0),
        "members": int(facts.get("members") or 0),
        "sampled_pings": int((result.get("messages") or {}).get("sampled_pings") or 0),
    }


def record_verify_history(guild: str, result: dict, started: float) -> None:
    """One row for a read-back someone asked for.

    A manual Verify is a run too: it can take fifteen seconds, it can fail,
    and the operator asks "what did it say last time" about it exactly as
    often as about a nuke. The sweep writes one row per guild.
    """
    rows = read_history()
    rows.append({
        "id": f"{int(time.time() * 1000)}-{os.getpid()}-{next(RUN_SEQ)}-v",
        "kind": "verify",
        "argv": ["verify.py", "--guild", str(guild), "--json"],
        "started": float(started),
        "ended": time.time(),
        "code": 0 if result.get("ok") else 1,
        "guild": str(guild),
        "dry_run": False,
        "bots": "",
        "pings": 0,
        "bans": 0,
        "line": verify_summary(result),
        # A verdict line is a sentence; the numbers behind it are the evidence.
        # Kept compact on purpose: role names would triple the file.
        "facts": compact_facts(result),
    })
    write_history(rows)


def close_run(row: dict | None, code: int, stopped: bool = False, last: str = "") -> None:
    """Stamp the row open_run wrote. Missing row is not an error.

    ``last`` is the final line the child printed. The detail pane calls that
    column "verdict"; without it every row opened on the same dash, which reads
    as a field that does not work rather than a run that said nothing.
    """
    if not row:
        return
    rows = read_history()
    for candidate in rows:
        if candidate.get("id") == row.get("id"):
            candidate.update({
                "ended": time.time(),
                "code": int(code),
                "stopped": bool(stopped),
                "pings": int(METRICS.get("pings") or 0),
                "bans": int(METRICS.get("bans") or 0),
                "line": str(last or "")[:240],
            })
            break
    else:
        return
    write_history(rows)


def stamp_facts(row: dict | None, facts: dict | None) -> bool:
    """Attach a read-back to the history row that claimed it.

    A nuke's row says what was sent. The verify result is the only part that
    says what landed, so it rides on the same row instead of living only in the
    Deploy badge, which the next run overwrites. Returns True when the file
    changed, so the caller can push the row to a panel that is already open.
    """
    if not row or not isinstance(facts, dict) or not facts:
        return False
    rows = read_history()
    for candidate in rows:
        if candidate.get("id") == row.get("id"):
            candidate["facts"] = facts
            write_history(rows)
            return True
    return False


def mark_interrupted_runs() -> int:
    """Stamp rows a dead panel left open.

    The server owns every child it spawns, so a fresh process cannot have a
    live run. A row with no end time is a panel that went away mid-run — left
    alone it would paint "running" forever, which is the one thing it is not.
    """
    rows = read_history()
    changed = 0
    for row in rows:
        if row.get("ended"):
            continue
        row.update({
            "ended": float(row.get("started") or time.time()),
            "interrupted": True,
        })
        changed += 1
    if changed:
        write_history(rows)
    return changed


def history_snapshot(limit: int = 12) -> list[dict]:
    rows = read_history()[-limit:]
    rows.reverse()
    return rows


PINGS_RE = re.compile(r"(\d[\d,]*)\s+pings\b")
# Not every module says "pings". A nuke says "sent 20 messages", a webhook run
# says "done - 480 webhook messages", and Omega prints the count inside a phase
# dict. Matching only the word "pings" left the headline stat at 0 after a live
# nuke that sent 20.
SENT_RE = re.compile(r"\bsent\s+(\d[\d,]*)\s+messages\b")
# The modules separate the word from the count with an em dash, not a hyphen:
# "done — 120 webhook messages". A hyphen-only pattern matched nothing and the
# webhook module recorded zero on a live run that sent 120.
DASH = "-\u2013\u2014"
WEBHOOK_SENT_RE = re.compile(rf"\bdone\s*[{DASH}]\s*(\d[\d,]*)\s+webhook messages\b")
# Loop prints its count per cycle as "cycle done — 3 channels, 12 messages".
# The launcher sums the cycles and prints the total; this keeps the panel's own
# count honest when it reads a standalone stream.
MESSAGES_RE = re.compile(r"\b(\d[\d,]*)\s+messages\b")
# Mass DM is a message run too, and it counts its own way: "done — 120 DMs".
DM_SENT_RE = re.compile(rf"\bdone\s*[{DASH}]\s*(\d[\d,]*)\s+DMs?\b")
# Silent Ban reports "12 banned, 0 failed". Purge prints its bans inside a dict,
# which the dict branch below already reads; this is the sentence shape.
BANNED_RE = re.compile(r"\b(\d[\d,]*)\s+banned\b")
# The fleet launcher prints one table row per bot and then the sum. The rows
# match "<n> pings", so the high-water mark below would stop at the busiest
# single bot: ten bots that each sent 20 would read 20, not 200. The summary is
# the true number and it arrives last.
TOTAL_PINGS_RE = re.compile(r"\btotal pings\s*:\s*([\d,]+)")
RATE_RE = re.compile(r"([\d.]+)\s+msg/s")
GOV_RE = re.compile(r"gov=(\d+)rps")
PHASE_RE = re.compile(r"\[OMEGA\]\s+([a-z_]+)\s*:")
TAG_RE = re.compile(r"^\[([^\]]+)\]\s*")


def _count(raw: str) -> int:
    """A reported count, commas and all."""
    return int(str(raw).replace(",", ""))


def _bump(key: str, value: int) -> None:
    """Raise a counter, never lower it.

    Modules report totals in different shapes and at different moments: a nuke
    prints "sent 20 messages" once at the end, a webhook run prints "done - 480
    webhook messages", and Omega prints a phase dict for steps that sent
    nothing at all. Assigning would let the last, smallest line win, and the
    chip would fall back to zero while the run was still going.
    """
    value = int(value)
    if value > int(METRICS.get(key) or 0):
        METRICS[key] = value


def parse_metrics(line: str) -> None:
    tag = TAG_RE.match(line)
    if tag and tag.group(1) not in ("OMEGA", "AUTO", "api", "run", "nuke", "auto"):
        METRICS["bot"] = tag.group(1)
    phase = PHASE_RE.search(line)
    if phase:
        METRICS["phase"] = phase.group(1)
    rate = RATE_RE.search(line)
    if rate:
        METRICS["msg_s"] = float(rate.group(1))
    gov = GOV_RE.search(line)
    if gov:
        METRICS["rps"] = float(gov.group(1))
    pings = PINGS_RE.search(line)
    if pings:
        _bump("pings", _count(pings.group(1)))
    sent = SENT_RE.search(line)
    if sent:
        _bump("pings", _count(sent.group(1)))
    webhook = WEBHOOK_SENT_RE.search(line)
    if webhook:
        _bump("pings", _count(webhook.group(1)))
    messages = MESSAGES_RE.search(line)
    if messages:
        _bump("pings", _count(messages.group(1)))
    dm = DM_SENT_RE.search(line)
    if dm:
        _bump("pings", _count(dm.group(1)))
    banned = BANNED_RE.search(line)
    if banned:
        _bump("bans", _count(banned.group(1)))
    total = TOTAL_PINGS_RE.search(line)
    if total:
        _bump("pings", _count(total.group(1)))
    # Omega and the fleet report totals as a dict that Python prints in single
    # quotes. "messages" is the same number under the name the phase uses.
    for key, field in (("pings", "pings"), ("pings", "messages"), ("bans", "banned")):
        marker = f"'{field}':"
        if marker not in line:
            continue
        match = re.search(marker + r"\s*(\d+)", line)
        if match:
            _bump(key, match.group(1))


def child_alive() -> bool:
    proc = RUN["proc"]
    return proc is not None and proc.returncode is None


# ---------------------------------------------------------------------------
# process lifetime - a panel that dies must not leave a run behind
# ---------------------------------------------------------------------------
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_JOB_HANDLE = None
_KERNEL32 = None


def _kernel32():
    """kernel32 with the 64-bit signatures ctypes gets wrong by default."""
    global _KERNEL32
    if _KERNEL32 is not None:
        return _KERNEL32
    import ctypes
    from ctypes import wintypes

    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.CreateJobObjectW.restype = wintypes.HANDLE
    lib.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    lib.SetInformationJobObject.restype = wintypes.BOOL
    lib.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                            wintypes.LPVOID, wintypes.DWORD]
    lib.AssignProcessToJobObject.restype = wintypes.BOOL
    lib.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    lib.OpenProcess.restype = wintypes.HANDLE
    lib.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    lib.IsProcessInJob.restype = wintypes.BOOL
    lib.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                   ctypes.POINTER(wintypes.BOOL)]
    lib.GetExitCodeProcess.restype = wintypes.BOOL
    lib.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                       ctypes.POINTER(wintypes.DWORD)]
    lib.CloseHandle.restype = wintypes.BOOL
    lib.CloseHandle.argtypes = [wintypes.HANDLE]
    _KERNEL32 = lib
    return lib


def _kill_on_close_job():
    """A Windows job that takes its members down with this process.

    ``/api/stop`` kills the tree by hand, but a panel that dies without running
    any code - Task Manager, a crash, the installer replacing files - never
    reaches that code, and the module keeps a live gateway session against
    Discord with nobody watching it. A job object created with
    ``KILL_ON_JOB_CLOSE`` hands that cleanup to the OS: when the last handle to
    the job closes, which is this process exiting, Windows terminates every
    process still assigned to it.
    """
    global _JOB_HANDLE
    if os.name != "nt":
        return None
    if _JOB_HANDLE is not None:
        return _JOB_HANDLE
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    lib = _kernel32()
    job = lib.CreateJobObjectW(None, None)
    if not job:
        log(f"[run] no job object: {ctypes.get_last_error()}", "warn")
        return None
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = lib.SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(limits), ctypes.sizeof(limits))
    if not ok:
        # Without the limit the job is decorative, and a decorative handle is
        # worse than none: it would look like cleanup that never happens.
        log(f"[run] job limits refused: {ctypes.get_last_error()}", "warn")
        lib.CloseHandle(job)
        return None
    _JOB_HANDLE = job
    return job


def _adopt_into_job(pid: int) -> bool:
    """Put a spawned child - and everything it spawns - into the job."""
    job = _kill_on_close_job()
    if not job:
        return False
    import ctypes

    lib = _kernel32()
    handle = lib.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
    if not handle:
        log(f"[run] could not open child {pid}: {ctypes.get_last_error()}", "warn")
        return False
    try:
        if not lib.AssignProcessToJobObject(job, handle):
            log(f"[run] could not adopt child {pid}: {ctypes.get_last_error()}", "warn")
            return False
        return True
    finally:
        lib.CloseHandle(handle)


def _in_job(pid: int) -> bool:
    """Whether a process is a member of our job. Windows only; used by tests."""
    job = _kill_on_close_job()
    if not job:
        return False
    import ctypes
    from ctypes import wintypes

    lib = _kernel32()
    handle = lib.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        member = wintypes.BOOL(False)
        if not lib.IsProcessInJob(handle, job, ctypes.byref(member)):
            return False
        return bool(member.value)
    finally:
        lib.CloseHandle(handle)


async def kill_tree(proc) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/T", "/F", "/PID", str(proc.pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(killer.wait(), 20)
    except Exception:  # noqa: BLE001 - fall through to a direct kill
        pass
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), 5)
    except asyncio.TimeoutError:
        pass


# ---------------------------------------------------------------------------
# verify — ask Discord what is actually there
# ---------------------------------------------------------------------------
# The pipeline prints what it *tried*. `tools/verify.py` prints what Discord
# *has*. Until now that second half was only reachable from a shell, so the panel
# could show a green run that never landed a channel. One shared result, read by
# the route and by /api/state, so a reload still shows the last read-back.
VERIFY: dict = {"busy": False, "last": {}, "at": 0.0, "guild": "", "by_guild": {}, "sweep": {}}
VERIFY_TIMEOUT = 45.0
# The sweep is one child per server, one at a time, each with its own 45 s
# ceiling and no ceiling of its own: twenty-five servers nobody could read ran
# eighteen minutes inside a single /api/verify_all request, with VERIFY["busy"]
# holding every other read-back off the whole time. VERIFY_SWEEP_SECONDS is the
# budget for the job, not for the server - the same rule the probe, the media
# pool and the read-back itself already follow.
VERIFY_SWEEP_SECONDS = 150.0
# Below this there is not enough left for a child to log in and answer, so the
# server is recorded as not read instead of spending the budget on a corpse.
SWEEP_MIN_ATTEMPT = 3.0


def verify_path() -> Path:
    # Beside the config, like runs.json: a read-back is an answer about a real
    # server, and it is still the answer after the shell restarts.
    return state_home() / "verify.json"


def _float_or(value, default: float = 0.0) -> float:
    """A number from a file that may hold anything."""
    try:
        return float(value)
    except BAD_NUMBER:
        return default


def load_verify() -> None:
    target = verify_path()
    if not target.is_file():
        return
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    last = payload.get("verify")
    if isinstance(last, dict):
        VERIFY.update({
            "last": last,
            # A hand-edited "at": "soon" raised out of load_verify, and this is
            # called at import — one bad scalar kept the whole panel from
            # booting. A timestamp that is not a number is simply not a time.
            "at": _float_or(payload.get("at")),
            "guild": str(payload.get("guild") or ""),
        })
    # One badge per guild survives the restart too: the panel is a wall of
    # servers, and "which of these was actually built" is the whole question.
    known = payload.get("by_guild")
    if not isinstance(known, dict):
        return
    cleaned = {}
    for key, row in known.items():
        if not isinstance(row, dict) or not str(key).strip():
            continue
        try:
            cleaned[str(key)] = {
                "ok": bool(row.get("ok")),
                "at": float(row.get("at") or 0),
                "line": str(row.get("line") or ""),
                "channels": int(row.get("channels") or 0),
            }
        except BAD_NUMBER:
            continue
    VERIFY["by_guild"].update(cleaned)


def save_verify() -> None:
    payload = {
        "verify": VERIFY["last"],
        "at": VERIFY["at"],
        "guild": VERIFY["guild"],
        "by_guild": VERIFY["by_guild"],
    }
    try:
        verify_path().parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(verify_path(), payload)
    except OSError as exc:
        log(f"[verify] could not save the read-back: {exc}", "warn")


load_verify()


def _json_object(text: str) -> dict:
    """First JSON object in a stdout blob, or {}.

    verify.py prints its report with json.dumps(indent=2), but a library warning
    can land on the same stream first, so the parse starts at the first brace
    instead of at character zero.
    """
    start = text.find("{")
    if start < 0:
        return {}
    try:
        value, _end = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def _verify_child(argv: list[str], timeout: float) -> tuple[int, str]:
    """Run verify.py once and hand back (exit code, output).

    Kept separate from everything else on purpose: nothing above this line knows
    Discord exists, so a test can stand in for the network by replacing this one
    function.
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["CONFIG_PATH"] = str(config_path())
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(ROOT),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0),
    )
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        await kill_tree(proc)
        return 124, ""
    return int(proc.returncode or 0), out.decode("utf-8", "replace")


def verify_argv(guild: str, expect_channels=None, flags: dict | None = None) -> list[str]:
    flags = flags or {}
    argv = child_cmd("verify.py") + [
        "--config", str(config_path()),
        "--guild", str(guild),
        "--json",
    ]
    got = clamp_count("channels", expect_channels)
    if got is not None:
        argv += ["--expect-channels", str(got)]
    if flags.get("expect_name"):
        argv += ["--expect-name", str(flags["expect_name"])]
    if flags.get("expect_icon"):
        argv.append("--expect-icon")
    if flags.get("expect_topics"):
        argv.append("--expect-topics")
    return argv


async def run_verify(guild: str, expect_channels=None, flags: dict | None = None,
                     timeout: float = VERIFY_TIMEOUT) -> dict:
    """One read-back, logged, shared. Returns the dict the route sends back."""
    argv = verify_argv(guild, expect_channels, flags)
    log(f"[verify] reading back guild {guild}…")
    failure = ""
    try:
        code, out = await _verify_child(argv, timeout)
    except OSError as exc:
        # A read-back is a child process like any run. A missing interpreter or
        # a removed verify.py raised straight out of /api/verify as a 500 that
        # named no file, and out of the run's own exit hook, where it took the
        # log pump with it. Same rule as spawn(): say what could not start.
        code, out = 0, ""
        failure = f"could not start the read-back: {exc.strerror or exc}"[:200]
        log(f"[verify] {failure}", "bad")
    payload = _json_object(out)

    if failure:
        result = {"guild": str(guild), "facts": None, "problems": [], "ok": False,
                  "error": failure}
    elif code == 124:
        result = {"guild": str(guild), "facts": None, "problems": [], "ok": False,
                  "error": f"timed out after {timeout:.0f}s"}
    elif not payload:
        result = {"guild": str(guild), "facts": None, "problems": [], "ok": False,
                  "error": f"verify printed nothing usable (exit {code})"}
    else:
        result = payload

    facts = result.get("facts") or {}
    problems = result.get("problems") or []
    name = facts.get("name") or result.get("guild") or guild
    if result.get("ok"):
        messages = (result.get("messages") or {}).get("sampled_pings", 0)
        log(
            f"[verify] {name}: {facts.get('channels', 0)} channels · "
            f"{facts.get('roles', 0)} roles · {messages} pings sampled · ok",
            "good",
        )
    else:
        detail = "; ".join(str(p) for p in problems[:3]) or result.get("error") or "not ok"
        log(f"[verify] {name}: {detail}", "bad")

    VERIFY["last"] = result
    VERIFY["at"] = time.time()
    VERIFY["guild"] = str(guild)
    VERIFY["by_guild"][str(guild)] = verify_entry(result)
    save_verify()
    return result


def verify_summary(result: dict) -> str:
    """One line for the panel: what landed, and what did not."""
    facts = result.get("facts") or {}
    if not facts:
        return result.get("error") or "could not read the guild back"
    problems = result.get("problems") or []
    line = (
        f"{facts.get('name') or result.get('guild')} · "
        f"{facts.get('channels', 0)} channels · {facts.get('roles', 0)} roles · "
        f"{facts.get('topics', 0)} topics"
    )
    if problems:
        return line + " · " + "; ".join(str(p) for p in problems[:2])
    return line + " · ok"


def verify_entry(result: dict) -> dict:
    """The compact, per-guild form the server cards render."""
    facts = result.get("facts") or {}
    return {
        "ok": bool(result.get("ok")),
        "at": time.time(),
        "line": verify_summary(result),
        "channels": int(facts.get("channels") or 0),
    }


def clear_stale_badges() -> bool:
    """Forget every per-guild badge, on disk too, when a run has rewritten rooms.

    A badge says "this is what the room held when I read it". Once a run lands,
    that sentence is about a room that no longer exists, and the panel showing
    it is the panel lying. Clearing here means an unread guild says "unverified"
    until the read-back the run itself triggers fills it in.
    """
    if not VERIFY["by_guild"]:
        return False
    VERIFY["by_guild"].clear()
    save_verify()
    return True


def verify_snapshot() -> dict:
    last = VERIFY["last"] or {}
    return {
        "busy": VERIFY["busy"],
        "at": VERIFY["at"],
        "guild": VERIFY["guild"],
        "ok": bool(last.get("ok")),
        "line": verify_summary(last) if last else "",
        "problems": last.get("problems") or [],
        "facts": last.get("facts") or {},
        "by_guild": dict(VERIFY["by_guild"]),
        "sweep": dict(VERIFY["sweep"]),
    }


async def update_verify(guild: str, expect_channels=None, flags: dict | None = None) -> dict | None:
    """One read-back at a time, announced to the page. None while one runs."""
    if VERIFY["busy"]:
        return None
    VERIFY["busy"] = True
    await broadcast_state()
    try:
        return await run_verify(guild, expect_channels, flags)
    finally:
        VERIFY["busy"] = False
        await broadcast_state()


def verify_blocked() -> web.Response | None:
    """The 409 a read-back gets while the loop owns the guild.

    ``child_alive()`` only covers a run that is already writing. The supervisor
    spends most of its life between cycles: armed, waiting, one tick away from
    a spawn. A 45s read that starts in that gap samples a room the next cycle
    is rewriting, and the badge it writes describes a room that no longer
    exists. One reader at a time — the loop is the other reader.
    """
    if supervisor().state.get("enabled"):
        return web.json_response(
            {"ok": False, "error": "the loop is armed — disarm it before reading back"},
            status=409,
        )
    return None


async def api_verify(request: web.Request) -> web.Response:
    body = await request_body(request)
    body = body or {}
    expect_icon = _flag(body, "expect_icon", False)
    expect_topics = _flag(body, "expect_topics", False)
    for key, value in (("expect_icon", expect_icon), ("expect_topics", expect_topics)):
        if value is None:
            return web.json_response(
                {"ok": False, "error": f"{key} must be true or false"}, status=400)
    guild = str(body.get("guild") or "").strip()
    panel = deploy.read_panel(config_path())
    if not guild:
        guild = str(panel.get("last_guild") or "")
    if not guild:
        return web.json_response(
            {"ok": False, "error": "pick a server, or pass ?guild="}, status=400
        )
    if not guild_id_ok(guild):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)
    if VERIFY["busy"]:
        return web.json_response({"ok": False, "error": "a read-back is already running"}, status=409)
    blocked = verify_blocked()
    if blocked is not None:
        return blocked
    if child_alive():
        # A read while the fleet is writing reads a half-built room and calls
        # it broken. The run's own exit hook does the read-back instead.
        return web.json_response(
            {"ok": False, "error": "a run is active — verify after it exits"}, status=409
        )
    timeout = body.get("timeout")
    kwargs = {}
    if isinstance(timeout, (int, float)):
        kwargs["timeout"] = max(8.0, min(120.0, float(timeout)))
    started = time.time()
    result = await update_verify(
        guild,
        body.get("expect_channels"),
        {
            "expect_name": body.get("expect_name") or "",
            "expect_icon": expect_icon,
            "expect_topics": expect_topics,
        },
        **kwargs,
    )
    if result is None:
        return web.json_response({"ok": False, "error": "a read-back is already running"}, status=409)
    record_verify_history(guild, result, started)
    return web.json_response({
        "ok": True,
        "verify": result,
        "line": verify_summary(result),
        "by_guild": dict(VERIFY["by_guild"]),
    })


async def run_verify_sweep(guilds: list[str], expect_channels=None) -> list[dict] | None:
    """Read every named guild back, one at a time, inside one job budget.

    One bot session per read and a 45s ceiling each: in parallel they would
    rate-limit each other and a sweep would answer slower than a queue.

    Sequential is why the budget is here. Twenty-five servers that no bot can
    see cost up to eighteen minutes, and the request that asked for them held
    VERIFY["busy"] the whole time - every other read-back answered 409 while a
    sweep nobody was watching ground through ids Discord has never heard of.
    The sweep now stops at VERIFY_SWEEP_SECONDS: servers already read keep their
    answer, the rest are recorded as not read, and the summary says so.
    """
    if VERIFY["busy"]:
        return None
    VERIFY["busy"] = True
    VERIFY["sweep"] = {"total": len(guilds), "done": 0, "guild": ""}
    await broadcast_state()
    results = []
    deadline = time.monotonic() + max(1.0, float(VERIFY_SWEEP_SECONDS))
    unread = 0
    try:
        for guild in guilds:
            left = deadline - time.monotonic()
            if left < SWEEP_MIN_ATTEMPT:
                # Not a pass and not a failure: nobody asked Discord yet. A row
                # that says which of the two it is keeps the summary honest.
                unread += 1
                results.append({
                    "guild": str(guild),
                    "ok": False,
                    # `unread`, not `skipped`: the route already reports
                    # `skipped` for servers over the 25-item cap.
                    "unread": True,
                    "line": f"not read: the {VERIFY_SWEEP_SECONDS:.0f}s sweep budget ran out",
                })
                VERIFY["sweep"]["done"] = len(results)
                continue
            VERIFY["sweep"]["guild"] = str(guild)
            await broadcast_state()
            started = time.time()
            result = await run_verify(guild, expect_channels, timeout=min(VERIFY_TIMEOUT, left))
            record_verify_history(guild, result, started)
            results.append({
                "guild": str(guild),
                "ok": bool(result.get("ok")),
                "line": verify_summary(result),
            })
            VERIFY["sweep"]["done"] = len(results)
            await broadcast_state()
        if unread:
            log(
                f"[verify] sweep budget of {VERIFY_SWEEP_SECONDS:.0f}s spent — "
                f"{unread} of {len(guilds)} server(s) not read",
                "warn",
            )
    finally:
        VERIFY["busy"] = False
        VERIFY["sweep"] = {}
        await broadcast_state()
    return results


def sweep_summary(results: list[dict], skipped: int = 0) -> str:
    ok = sum(1 for row in results if row.get("ok"))
    # A row the sweep never reached is not a mismatch: nobody asked Discord.
    # Counting it as one made a budget stop read as twenty-five broken servers.
    unread = sum(1 for row in results if row.get("unread"))
    size = len(results) + max(0, skipped)
    head = f"{ok}/{size} servers read back"
    if skipped:
        # The sweep is capped so one click cannot spend an hour on read-backs,
        # but the cap used to be silent: 31 servers read "25/25 · all ok".
        head += f" ({skipped} over the {len(results)}-item cap)"
    failed = [row for row in results if not row.get("ok") and not row.get("unread")]
    if not failed:
        if unread:
            return f"{head} · {unread} not read (budget spent)"
        return f"{head} · all ok"
    # Naming every failure made the line unreadable at scale: 24 servers that
    # no bot could see produced one sentence repeating the same clause 24
    # times, and the operator's toast showed the first 30 characters of it.
    # Three distinct reasons and a count say the same thing in one screen.
    reasons: list[str] = []
    for row in failed:
        reason = ((VERIFY["by_guild"].get(row["guild"]) or {}).get("line")
                  or row.get("line") or "failed").split(" · ")[0].strip()
        reason = reason[:80] or "failed"
        if reason not in reasons:
            reasons.append(reason)
    shown = ", ".join(reasons[:3])
    if len(reasons) > 3:
        shown += f" (+{len(reasons) - 3} more reasons)"
    line = f"{head} · mismatch: {shown}"
    if unread:
        line += f" · {unread} not read"
    return line


async def api_verify_all(request: web.Request) -> web.Response:
    body = await request_body(request)
    body = body or {}
    if VERIFY["busy"]:
        return web.json_response({"ok": False, "error": "a read-back is already running"}, status=409)
    blocked = verify_blocked()
    if blocked is not None:
        return blocked
    if child_alive():
        return web.json_response(
            {"ok": False, "error": "a run is active — verify after it exits"}, status=409
        )
    guilds = body.get("guilds")
    if not isinstance(guilds, list) or not guilds:
        # `guild` is the single-server route's key. Accepting it here read as
        # "no filter" and swept every server in the panel — a typo that spends
        # a 45s verify child per guild and answers for servers never asked about.
        if "guild" in body:
            return web.json_response(
                {"ok": False,
                 "error": "this route sweeps a list — pass guilds: [\"<id>\", …]"},
                status=400)
        # The sweep is "every server the panel shows", so it asks the same
        # inventory the panel does instead of trusting a client-side list.
        try:
            inventory = await hydrate()
        except Exception as exc:  # noqa: BLE001 - a dead token is not a dead panel
            return web.json_response(
                {"ok": False, "error": f"could not hydrate the fleet: {exc}"}, status=502
            )
        guilds = [row["id"] for row in inventory.get("guilds") or []]
    # A guild id is a string or an int. str() on anything else turns None into
    # "None" and a dict into its repr, which then spends a 45s verify child on
    # an id Discord has never heard of.
    guilds = [
        str(guild).strip()
        for guild in guilds
        if isinstance(guild, (str, int)) and not isinstance(guild, bool)
        and str(guild).strip() and guild_id_ok(str(guild).strip())
    ]
    skipped = max(0, len(guilds) - 25)
    guilds = guilds[:25]
    if not guilds:
        return web.json_response({"ok": False, "error": "no servers to read back"}, status=400)
    results = await run_verify_sweep(guilds, body.get("expect_channels"))
    if results is None:
        return web.json_response({"ok": False, "error": "a read-back is already running"}, status=409)
    return web.json_response({
        "ok": True,
        "results": results,
        "line": sweep_summary(results, skipped),
        "skipped": skipped,
        "by_guild": dict(VERIFY["by_guild"]),
    })


def wants_sweep(label: str, argv: list[str], code: int) -> bool:
    """A clean live nuke-all earns a read-back of every server it touched.

    A single-guild run reads one guild back; a nuke-all has no one guild, but
    every server in it was just claimed to be built, so every server gets held
    to that. A dry run never reached Discord, and a failed run already has the
    problem in its output.
    """
    if label != "NUKE" or code != 0:
        return False
    if "--dry-run" in argv:
        return False
    return not _auto_verify_guild(argv)


async def auto_verify_all() -> list[dict] | None:
    """Read the whole inventory back after a run, with the configured claim."""
    try:
        inventory = await hydrate(force=True)
    except Exception as exc:  # noqa: BLE001 - a dead token is not a dead panel
        log(f"[verify] could not inventory the fleet: {exc}", "warn")
        return None
    guilds = [row["id"] for row in inventory.get("guilds") or []]
    skipped = max(0, len(guilds) - 25)
    guilds = guilds[:25]
    if not guilds:
        log("[verify] the run reported no servers to read back.", "warn")
        return None
    if skipped:
        log(f"[verify] {skipped} server(s) over the 25-item sweep cap were not read", "warn")
    results = await run_verify_sweep(
        guilds, (read_cfg().get("omega") or {}).get("channels")
    )
    if results:
        level = "good" if all(row["ok"] for row in results) else "warn"
        log(f"[verify] {sweep_summary(results, skipped)}", level)
    return results


def _auto_verify_guild(argv: list[str]) -> str:
    """The guild a finished run belongs to, or "".

    Only a live single-guild fleet run earns a read-back: a dry run never
    touched Discord, and a nuke-all has no one guild to ask about. Every module
    launcher passes its scope as ``--guild`` instead of ``--guilds``, so both
    spellings are read - a purge row that does not name its server is a row the
    operator cannot place later.
    """
    if "--dry-run" in argv:
        return ""
    guild = ""
    for index, arg in enumerate(argv):
        if arg in ("--guilds", "--guild") and index + 1 < len(argv):
            guild = argv[index + 1]
        elif arg.startswith("--guilds=") or arg.startswith("--guild="):
            guild = arg.split("=", 1)[1]
    return guild.split(",")[0].strip() if guild else ""


def read_back_plan(label: str, argv: list[str], code: int,
                   stopped: bool) -> tuple[str, int | None]:
    """The read-back a finished run earns: (guild, expected channels or None).

    Nuke is held to the configured channel budget because the run claimed that
    budget landed. Every other module has its own budget, so it is only looked
    at - a look is never a failure, and the badge still fills in. Clean Exit is
    skipped: its leave path removes the bot, and reading the guild back would
    report "not found" for a run that did exactly what it was told.
    """
    if stopped or code != 0:
        return "", None
    guild = _auto_verify_guild(argv)
    if not guild or label == "CLEAN":
        return "", None
    claim = (read_cfg().get("omega") or {}).get("channels") if label == "NUKE" else None
    return guild, claim


def verdict_text(line: str) -> bool:
    """Whether a run's line is worth putting in the history row's verdict.

    The launcher always prints its tally after the module is done — the
    per-bot exit codes, the "finished in" banner, the pings table — and those
    say nothing about what the run did. Modules also open with a hello and
    close with "gateway closed", which are equally empty. Everything else is
    the last real thing the run said.
    """
    text = line.strip()
    if not text:
        return False
    if re.match(r"^\S+\s+exit\s+\d+$", text):
        return False
    if re.match(r"^\S+\s+[\d,]+\s+pings$", text):
        return False
    if "finished in" in text and re.search(r"\d+(?:\.\d+)?s$", text):
        return False
    if text.startswith("total pings") or text.startswith("failed:"):
        return False
    if re.search(r"ready\s*[-\u2013\u2014]\s*\d+\s+guild", text):
        return False
    if "guild(s) in scope" in text or "gateway closed" in text:
        return False
    # discord.py's own loggers are transport noise: a rate limit, a reconnect,
    # a shard resuming. They are the last thing a struggling run prints, so the
    # verdict column ended up reading "Webhook ID … is rate limited" instead of
    # what the run actually did.
    if re.search(r"\[(?:DEBUG|INFO|WARNING|ERROR)\s*\]\s*discord(?:\.|$)", text):
        return False
    # A launcher's closing bookkeeping block ends on the path of its own report
    # ("report       : C:\\…\\autopilot.jsonl"). That is a filename, not a
    # result — it was hiding the cycle line that said what actually happened.
    if re.match(r"^\s*[A-Za-z][\w .-]{0,24}\s*:\s*(?:[A-Za-z]:[\\/]|/)", text):
        return False
    # The same block's tally rows ("cycles       : 1 (1 verified)") are padded
    # columns, not results: they hid Loop's "cycle 1 ok · guild … · 15 pings"
    # line the same way the report path did. Only padded keys are bookkeeping —
    # a module's own "clean: ban: …" or "[b1] [OMEGA] ban: {…}" is a result and
    # stays. Two-or-more spaces before the colon is the tell; one is prose.
    if re.match(r"^\s*[A-Za-z][\w .-]{0,24}\s{2,}:", text):
        return False
    return True


async def pump(proc, label: str) -> None:
    """Relay a child's stdout to the log and to the metrics chip."""
    assert proc.stdout is not None
    last = ""
    fallback = ""
    while True:
        raw = await proc.stdout.readline()
        if not raw:
            break
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line.strip():
            continue
        parse_metrics(line)
        log(line)
        # Every run ends on the launcher's own bookkeeping ("  b1  exit 0"), so
        # the row's verdict used to read like a field that does not work. Keep
        # the last line that says something about the work, and fall back to
        # the literal last line when a run only ever said hello.
        fallback = line.strip()
        if verdict_text(line):
            last = fallback
    code = await proc.wait()
    mine = RUN["proc"] is proc
    stopped = bool(RUN.get("stopped")) if mine else False
    elapsed = (time.time() - RUN["started"]) if mine and RUN["started"] else 0.0
    argv = list(RUN["argv"]) if mine else []
    row = RUN.get("row") if mine else None
    if mine:
        RUN.update({"proc": None, "kind": "", "started": 0.0, "cmd": [], "argv": [],
                    "row": None, "stopped": False})
        supervisor().note_exit(code, stopped=stopped)
        # The strip is a rate, not a memory: a finished run must not leave
        # "12.4 m/s" lit as if messages were still landing. The ping total stays
        # because it is the run's own count and the history row carries it too.
        METRICS.update({"msg_s": 0.0, "bans": 0, "phase": ""})
    if stopped:
        # The operator pressed Stop. That is the ending they asked for, so the
        # line is neutral and the code is not painted red — a chosen stop is not
        # a failure, and the history row says so too.
        log(f"[{label}] stopped by operator after {elapsed:.1f}s", "warn")
    else:
        log(f"[{label}] exited code={code}", "good" if code == 0 else "bad")
    close_run(row, code, stopped=stopped, last=last or fallback)
    # Every badge on the panel is a read of a room a finished run just rewrote.
    # Keeping them would let the deploy card claim "46 ch · ok" for a guild
    # holding one channel — the run's own read-back below fills in the truth,
    # and anything it does not cover goes back to "unverified".
    clear_stale_badges()
    await broadcast_state()
    if stopped:
        # A stopped flood leaves the guild half-built on purpose. Reading it back
        # would report the operator's own choice as a mismatch.
        return
    # The run said it was done; now ask Discord whether it was. A clean fleet
    # run reads back on its own so the panel never shows a green run that
    # landed nothing, and a bad one reads back too — the problems are the
    # useful half of a failure.
    guild, claim = read_back_plan(label, argv, code, stopped)
    if guild and not VERIFY["busy"]:
        try:
            result = await update_verify(guild, claim)
        except Exception as exc:  # noqa: BLE001 - the row is already closed
            # The read-back is a courtesy on top of a finished run. Anything it
            # raises past this point used to kill the pump task after the row
            # was closed and before the final state push, so the page kept the
            # last frame it had and never heard the run ended.
            log(f"[verify] the run's own read-back failed: {exc}", "warn")
            result = None
        # The read-back lands a moment after the row closed, so the panel that
        # is already open needs a fresh state or it shows the row without it.
        if result and result.get("facts") and stamp_facts(row, compact_facts(result)):
            await broadcast_state()
    elif wants_sweep(label, argv, code):
        log("[verify] the run covered every server — reading them all back.")
        asyncio.create_task(auto_verify_all())


async def spawn(argv: list[str], kind: str, env_extra: dict | None = None) -> dict:
    async with SPAWN_LOCK:
        if child_alive():
            return {"ok": False, "error": "a run is already active"}
        if VERIFY["busy"]:
            # A read-back samples a room over up to 45 seconds. A run that
            # starts in the middle rewrites it, and the badge that lands
            # describes a room that no longer exists — the loop holds its own
            # spawn for exactly this reason, and a hand-pressed Nuke waits too.
            return {"ok": False, "error": "a read-back is running — nuke after it finishes"}
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env["CONFIG_PATH"] = str(config_path())
        if env_extra:
            env.update(env_extra)
        log(f"[run] {' '.join(Path(argv[0]).name if i == 0 else a for i, a in enumerate(argv))}")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(ROOT),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            # A command line over the Windows limit, a missing interpreter, a
            # script that is not there: the child never existed. A 500 reads as
            # "the panel is broken" and leaves no clue; this says what failed.
            log(f"[run] could not start {Path(argv[0]).name}: {exc}", "bad")
            return {"ok": False,
                    "error": f"could not start the run: {exc.strerror or exc}"[:200]}
        RUN.update({"proc": proc, "kind": kind, "started": time.time(), "argv": argv,
                    "row": open_run(argv, kind), "stopped": False})
        # The job is what survives a panel that is killed outright: without it a
        # hard-closed panel left omega.py running against Discord for hours.
        _adopt_into_job(proc.pid)
        METRICS.update({"msg_s": 0.0, "pings": 0, "bans": 0, "phase": "", "bot": ""})
        if kind == "autopilot":
            supervisor().note_spawn(supervisor().remaining())
        asyncio.create_task(pump(proc, kind.upper()))
        await broadcast_state()
        return {"ok": True, "pid": proc.pid}


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
async def broadcast_state() -> None:
    snapshot = {
        "type": "run",
        "run": run_snapshot(),
        "metrics": dict(METRICS),
        "supervisor": supervisor().snapshot(live_state()),
        "verify": verify_snapshot(),
        "runs": history_snapshot(),
    }
    for queue in list(CLIENTS):
        try:
            queue.put_nowait(snapshot)
        except asyncio.QueueFull:
            CLIENTS.discard(queue)


async def metrics_ticker() -> None:
    """Push the live chip numbers while a child runs.

    `broadcast_state` only fires on spawn and exit; without a tick the meters
    would sit at whatever the last transition left them at.
    """
    while True:
        await asyncio.sleep(1.0)
        if child_alive():
            await broadcast_state()


def run_snapshot() -> dict:
    return {
        "active": child_alive(),
        "kind": RUN["kind"],
        "started": RUN["started"],
        "elapsed": (time.time() - RUN["started"]) if RUN["started"] else 0.0,
    }


def live_state() -> dict:
    """The shape the supervisor reads: is something running, and how far in."""
    run = run_snapshot()
    return {
        "running": run["active"],
        "kind": run["kind"],
        "started": run["started"],
        "pings": int(METRICS.get("pings") or 0),
    }


async def api_health(request: web.Request) -> web.Response:
    # `version` is the API shape, not the build: a client that speaks it must
    # keep working across releases. The build number is `app_version`.
    return web.json_response({"ok": True, "pid": os.getpid(), "version": 1,
                              "app_version": APP_VERSION})


async def api_state(request: web.Request) -> web.Response:
    try:
        data = await hydrate(force=request.query.get("force") == "1")
    except Exception as exc:  # noqa: BLE001
        return web.json_response({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=500)
    return web.json_response({"ok": True, **data, "run": run_snapshot(), "metrics": METRICS,
                              "app_version": APP_VERSION,
                              "supervisor": supervisor().snapshot(live_state()),
                              "verify": verify_snapshot(),
                              "runs": history_snapshot()})


async def api_panel(request: web.Request) -> web.Response:
    body = await request.json()
    panel = deploy.read_panel(config_path())
    for key, default in deploy.PANEL_DEFAULTS.items():
        if key not in body:
            continue
        # Same rule read_panel applies on the way out: a field of the wrong type
        # is a bug in the caller, and storing it would poison every later read.
        value = body[key]
        if isinstance(value, type(default)) or default is None:
            panel[key] = value
    # Heal stale keys on the way in as well, so a saved panel is always
    # consistent with the roster that produced it.
    panel = _live_panel(panel, deploy.bot_roster(read_cfg()))
    ok = deploy.write_panel(panel, config_path())
    return web.json_response({"ok": ok, "panel": panel})


async def api_tokens(request: web.Request) -> web.Response:
    body = await request.json()
    action = body.get("action")
    panel = deploy.read_panel(config_path())
    saved = [t for t in (panel.get("tokens") or []) if isinstance(t, dict)]
    if action == "add":
        raw = body.get("token")
        if not isinstance(raw, str):
            # `7` has no .strip(); a type slip is the caller's typo, not a 500.
            return web.json_response({"ok": False, "error": "token must be a string"}, status=400)
        token = raw.strip()
        if not token:
            return web.json_response({"ok": False, "error": "empty token"}, status=400)
        if any(t.get("token") == token for t in saved):
            return web.json_response({"ok": False, "error": "token already saved"}, status=409)
        log("[api] probing pasted token…")
        record = await deploy.probe_account(token, "pasted")
        if not record.get("ok"):
            return web.json_response(
                {"ok": False, "error": record.get("error") or "token rejected"}, status=400
            )
        saved.append({"token": token, "name": record.get("label") or "pasted"})
        panel["tokens"] = saved
        deploy.write_panel(panel, config_path())
        await hydrate(force=True)
        return web.json_response({"ok": True, "label": record.get("label")})
    if action == "remove":
        raw_token = body.get("token")
        if not isinstance(raw_token, str) or not raw_token.strip():
            return web.json_response({"ok": False, "error": "token must be a string"}, status=400)
        token = raw_token.strip()
        panel["tokens"] = [t for t in saved if t.get("token") != token]
        deploy.write_panel(panel, config_path())
        STATE["data"] = None
        await hydrate(force=True)
        return web.json_response({"ok": True})
    return web.json_response({"ok": False, "error": "unknown action"}, status=400)


async def api_settings(request: web.Request) -> web.Response:
    body = await request.json()
    cfg = read_cfg()
    omega = cfg.setdefault("omega", {})
    saved: dict = {}
    for key in COUNT_SPEC:
        if key not in body:
            continue
        got = clamp_count(key, body[key])
        if got is None:
            # A field that is not a number is a typo, not a request for the
            # default: leave the file alone and say nothing was written.
            continue
        omega[key] = got
        saved[key] = got
    if isinstance(body.get("phases"), list):
        omega["phases"] = clean_phases(body["phases"])
        saved["phases"] = omega["phases"]
    # Engine pacing. The panel presets drive this alongside the counts, so a
    # preset means one thing in both places instead of two unrelated knobs.
    speed = body.get("speed_preset")
    if isinstance(speed, str) and speed.strip().lower() in SPEED_PRESETS:
        cfg["speed_preset"] = speed.strip().lower()
        saved["speed_preset"] = cfg["speed_preset"]
    try:
        atomic_write_json(config_path(), cfg)
    except OSError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=500)
    log("[api] settings saved")
    # The echo is the clamp talking back: the panel adopts these numbers so the
    # inputs and the run can never disagree about what was actually stored.
    return web.json_response({"ok": True, "omega": saved})


async def api_nuke(request: web.Request) -> web.Response:
    body = await request.json()
    selected, unknown, bad = bots_from_body(body)
    if bad:
        return web.json_response({"ok": False, "error": bad}, status=400)
    if "all" in body and not isinstance(body.get("all"), bool):
        # "false" is a truthy string, and this flag means every server the
        # fleet is in. A value that is not a boolean is never an arm.
        return web.json_response({"ok": False, "error": "all must be true or false"}, status=400)
    if unknown:
        log(f"[api] dropping unknown bot key(s): {', '.join(unknown)}", "warn")
    if not selected:
        return web.json_response({"ok": False, "error": _no_bots_error(unknown)}, status=400)
    guild = "" if body.get("all") else str(body.get("guild") or "")
    if not guild and not body.get("all"):
        return web.json_response({"ok": False, "error": "pick a server, or arm NUKE ALL"}, status=400)
    if guild and not guild_id_ok(guild):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)

    # "false" is a truthy string. A nuke marked dry that then deletes is the
    # worst possible reading of a flag, so the value has to be a real boolean.
    dry_run = _flag(body, "dry_run")
    if dry_run is None:
        return web.json_response(
            {"ok": False, "error": "dry_run must be true or false"}, status=400)

    argv = child_cmd("nuke_fleet.py") + ["--bots", ",".join(selected)]
    if guild:
        argv += ["--guilds", guild]
    argv += ["--config", str(config_path())]
    if dry_run:
        argv.append("--dry-run")
    result = await spawn(argv, "nuke")
    if unknown and result.get("ok"):
        result["skipped"] = unknown
    return web.json_response(result)


INVITE_PERMS = 8  # administrator: every attack module needs it, so ask once


def invite_url(app_id: str) -> str:
    """The OAuth2 URL that puts a bot in a server it has never seen.

    ``bot_id`` and ``application_id`` are the same value for every bot made in
    the developer portal, which is why the probe can fill it from ``/users/@me``
    without a second call.
    """
    return (
        "https://discord.com/oauth2/authorize"
        f"?client_id={app_id}&scope=bot%20applications.commands&permissions={INVITE_PERMS}"
    )


def write_cfg(cfg: dict) -> bool:
    """Persist config.json. Same file, same encoding, as every other writer."""
    try:
        atomic_write_json(config_path(), cfg)
        return True
    except OSError as exc:
        log(f"[api] could not write {config_path()}: {exc}", "bad")
        return False


def bot_by_key(cfg: dict, key: str) -> dict | None:
    if not key:
        return None
    return next((bot for bot in deploy.bot_roster(cfg) if bot["key"] == key), None)


def token_of(bot: dict) -> str:
    """A stored bot token as a stripped string, whatever the file holds.

    config.json is hand-editable and ``token: 5`` was an ``AttributeError`` out
    of ``.strip()`` — a 500 on every branch of ``/api/bots`` that compares
    tokens, which is the whole panel token flow. ``deploy.bot_roster`` already
    coerces the same field; this is the same rule for the raw entries.
    """
    return str((bot or {}).get("token") or "").strip()


async def api_modules(request: web.Request) -> web.Response:
    """The ten original attacks, as the panel paints them.

    One source of truth: the catalogue in ``tools/modules.py`` is what
    ``tools/run_module.py`` runs, so a card and the process it starts cannot
    disagree about a field name or a default.
    """
    state = STATE.get("data")
    if state is None:
        try:
            await hydrate()
        except Exception as exc:  # noqa: BLE001 - a dead token is not a dead panel
            log(f"[api] modules: fleet unavailable ({type(exc).__name__}: {exc})", "warn")
        state = STATE.get("data") or {}
    roster = deploy.bot_roster(read_cfg())
    return web.json_response(
        {
            "ok": True,
            "modules": module_catalogue.public(),
            "bots": [{"key": bot["key"], "name": bot["name"]} for bot in roster],
            "guilds": [
                {"id": row["id"], "name": row["name"], "bots": row["bots"], "operator": row["operator"]}
                for row in _guild_rows(state)
            ],
            "busy": child_alive(),
            "run": run_snapshot(),
        }
    )


async def api_module(request: web.Request) -> web.Response:
    """Run one module. The launcher is the single child, it owns the fleet.

    Fanning out here would mean N processes to track and N ways to orphan one;
    ``tools/run_module.py`` keeps the control plane's one-child contract while
    still giving every bot its own process and its own token.
    """
    body = await request.json()
    module = module_catalogue.get(str(body.get("module") or ""))
    if module is None:
        return web.json_response(
            {
                "ok": False,
                "error": f"unknown module {body.get('module')!r}",
                "known": module_catalogue.ORDER,
            },
            status=400,
        )

    selected, unknown, bad = bots_from_body(body)
    if bad:
        return web.json_response({"ok": False, "error": bad}, status=400)
    if "all" in body and not isinstance(body.get("all"), bool):
        return web.json_response({"ok": False, "error": "all must be true or false"}, status=400)
    if unknown:
        log(f"[api] dropping unknown bot key(s): {', '.join(unknown)}", "warn")
    # A named but entirely unknown selection used to fall through to "run every
    # bot": a typo'd key in the Modules grid quietly widened the blast radius.
    # No `bots` key at all still means the whole fleet, which is what the
    # launcher does with no --bots.
    if not selected and body.get("bots"):
        return web.json_response({"ok": False, "error": _no_bots_error(unknown)}, status=400)
    if not selected and not deploy.bot_roster(read_cfg()):
        return web.json_response({"ok": False, "error": _no_bots_error(unknown)}, status=400)

    guild = str(body.get("guild") or "").strip()
    if not guild and not body.get("all"):
        # Every module honours GUILD_IDS, so an empty scope is "all the fleet's
        # guilds" - which is only ever what the caller meant if they said so.
        return web.json_response(
            {"ok": False, "error": "pick a server, or pass all: true"}, status=400
        )
    if guild and not guild_id_ok(guild):
        return web.json_response(
            {"ok": False, "error": "that server id is not a discord id"}, status=400)

    values = body.get("values") or {}
    if not isinstance(values, dict):
        return web.json_response({"ok": False, "error": "values must be an object"}, status=400)
    try:
        # Validated here so a typo is a 400 the panel can show, not a child that
        # starts and then reports it through the log ring.
        module_catalogue.env_for(module, values)
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)

    # Same rule as the nuke button: a module marked dry must never run live.
    dry_run = _flag(body, "dry_run")
    if dry_run is None:
        return web.json_response(
            {"ok": False, "error": "dry_run must be true or false"}, status=400)

    argv = child_cmd("run_module.py") + [
        "--module", module["key"],
        "--config", str(config_path()),
    ]
    if selected:
        argv += ["--bots", ",".join(selected)]
    if guild:
        argv += ["--guild", guild]
    for key, value in values.items():
        argv += ["--set", f"{key}={value}"]
    if dry_run:
        argv.append("--dry-run")

    result = await spawn(argv, module["key"])
    if unknown and result.get("ok"):
        result["skipped"] = unknown
    if result.get("ok"):
        result["module"] = module["name"]
    return web.json_response(result)


async def api_bots(request: web.Request) -> web.Response:
    """Add, remove, probe and invite the fleet's bot tokens.

    A bot token is a way in on its own: paste it, take the invite URL, accept it
    in the server, and the guild shows up in Deploy without any user session
    involved. That is the whole point of holding a bot token, so the panel does
    it end to end instead of asking for an operator account first.
    """
    body = await request.json()
    action = str(body.get("action") or "").strip().lower()
    cfg = read_cfg()
    bots = [bot for bot in (cfg.get("bots") or []) if isinstance(bot, dict)]

    if action == "add":
        raw = body.get("token")
        if not isinstance(raw, str):
            return web.json_response({"ok": False, "error": "token must be a string"}, status=400)
        token = raw.strip()
        if not token:
            return web.json_response({"ok": False, "error": "empty token"}, status=400)
        if any(token_of(bot) == token for bot in bots):
            return web.json_response({"ok": False, "error": "that token is already in the fleet"}, status=409)
        log("[api] probing pasted bot token…")
        record = await deploy.probe_account(token, "pasted bot")
        if not record.get("ok"):
            return web.json_response(
                {"ok": False, "error": record.get("error") or "token rejected"}, status=400
            )
        me = record.get("me") or {}
        if not me.get("bot"):
            # A user token in bots[] makes every module fail on identify, so it
            # is refused here with the reason instead of dying inside a child.
            return web.json_response(
                {"ok": False, "error": "that is a user token, not a bot token"}, status=400
            )
        app_id = str(me.get("id") or "")
        entry = {
            "token": token,
            "name": record.get("label") or "bot",
            "application_id": app_id,
            "bot_id": app_id,
        }
        bots.append(entry)
        cfg["bots"] = bots
        if not write_cfg(cfg):
            return web.json_response({"ok": False, "error": "could not write config.json"}, status=500)
        STATE["data"] = None
        await hydrate(force=True)
        log(f"[api] bot added: {entry['name']} · {len(record.get('manageable') or [])} server(s)", "good")
        return web.json_response(
            {
                "ok": True,
                "name": entry["name"],
                "app_id": app_id,
                "invite": invite_url(app_id) if app_id else "",
                "guilds": len(record.get("guilds") or []),
                "manageable": len(record.get("manageable") or []),
            }
        )

    if action == "remove":
        target = bot_by_key(cfg, str(body.get("key") or ""))
        if target is None:
            raw = body.get("token")
            token = raw.strip() if isinstance(raw, str) else ""
            target = next((b for b in deploy.bot_roster(cfg) if b["token"] == token), None)
        if target is None:
            return web.json_response({"ok": False, "error": "no such bot"}, status=404)
        cfg["bots"] = [bot for bot in bots if token_of(bot) != target["token"]]
        if not write_cfg(cfg):
            return web.json_response({"ok": False, "error": "could not write config.json"}, status=500)
        # The panel's saved selection is positional, so a removal shifts every
        # key after it. Heal it now or the next run targets the wrong bots.
        panel = _live_panel(deploy.read_panel(config_path()), deploy.bot_roster(cfg))
        deploy.write_panel(panel, config_path())
        STATE["data"] = None
        await hydrate(force=True)
        log(f"[api] bot removed: {target['name']}", "warn")
        return web.json_response({"ok": True, "removed": target["name"]})

    if action in ("invite", "probe"):
        target = bot_by_key(cfg, str(body.get("key") or ""))
        if target is None:
            return web.json_response({"ok": False, "error": "no such bot"}, status=404)
        app_id = target.get("app_id") or ""
        if not app_id:
            # Configs written before the panel managed bots have no app id.
            record = await deploy.probe_account(target["token"], target["name"])
            me = record.get("me") or {}
            app_id = str(me.get("id") or "")
            if app_id:
                for bot in bots:
                    if token_of(bot) == target["token"]:
                        bot["application_id"] = app_id
                        bot["bot_id"] = app_id
                cfg["bots"] = bots
                write_cfg(cfg)
        if action == "probe":
            record = await deploy.probe_account(target["token"], target["name"])
            return web.json_response(
                {
                    "ok": bool(record.get("ok")),
                    "error": record.get("error") or "",
                    "name": record.get("label") or target["name"],
                    "guilds": len(record.get("guilds") or []),
                    "manageable": len(record.get("manageable") or []),
                }
            )
        if not app_id:
            return web.json_response(
                {"ok": False, "error": "could not resolve the application id for that token"}, status=502
            )
        return web.json_response({"ok": True, "url": invite_url(app_id), "name": target["name"], "app_id": app_id})

    return web.json_response({"ok": False, "error": "unknown action"}, status=400)


async def start_autopilot(spec: dict) -> dict:
    """Build the autopilot argv from a spec and spawn it. One code path for the
    button and for the supervisor's own restarts."""
    selected, unknown = resolve_bots(spec.get("bots"))
    if unknown:
        log(f"[api] dropping unknown bot key(s): {', '.join(unknown)}", "warn")
    if not selected:
        return {"ok": False, "error": _no_bots_error(unknown)}
    if child_alive():
        return {"ok": False, "error": "a run is already active"}
    guild = "" if spec.get("all") else str(spec.get("guild") or "")
    if guild and not guild_id_ok(guild):
        # A loop armed against a string that is not an id pays for it every
        # interval; refuse at the one door both the button and the supervisor
        # come through.
        return {"ok": False, "error": "that server id is not a discord id"}

    # autopilot re-reads the config every cycle and hands a copy to both the
    # fleet and the verifier, so the bot selection has to live in the file it
    # reads. Same reasoning as gui.py's _dp_auto_cmd.
    #
    # Beside the config, not in TEMP: this copy carries every live bot token,
    # and %TEMP% outlives the app — an uninstall, a temp sweeper that copies
    # before it deletes, a support bundle collected from that folder. The
    # profile directory is where the tokens already live, so the copy adds no
    # new exposure and leaves nothing behind when the profile is removed.
    wanted = set(selected)
    cfg = json.loads(json.dumps(read_cfg()))
    cfg["bots"] = [
        bot for index, bot in enumerate(cfg.get("bots") or [])
        if f"b{index + 1}" in wanted
    ]
    filtered = state_home() / "run" / "autopilot_cfg.json"
    atomic_write_json(filtered, cfg)

    omega = cfg.get("omega") or {}
    channels = clamp_or("channels", spec.get("channels"), omega.get("channels"))
    messages = clamp_or("messages_per_channel", spec.get("messages"), omega.get("messages_per_channel"))
    interval = clamp_interval(spec.get("interval"))
    cycles = max(0, _int_or(spec.get("cycles")))

    argv = child_cmd("autopilot.py") + [
        "--config", str(filtered),
        "--cycles", str(cycles),
        "--interval", str(interval),
        "--channels", str(channels),
        "--messages", str(messages),
        "--expect-channels", str(channels),
    ]
    if guild:
        argv += ["--guilds", guild]
    if spec.get("expect_name"):
        argv += ["--expect-name", str(spec["expect_name"])]
    # A spec that predates the keys (an armed supervisor.json from an older
    # build) must not inherit "expect everything": ask the same question the
    # spec builder asks, so a guild with no icon is never held to one.
    icon_default, topics_default = brand_expectations(cfg)
    if spec.get("expect_icon", icon_default):
        argv.append("--expect-icon")
    if spec.get("expect_topics", topics_default):
        argv.append("--expect-topics")

    env_extra = {}
    route = supervisor().route()
    if route:
        # Read by functions/core.py:client_proxy() when omega builds its client.
        env_extra["NUKECORD_PROXY"] = route
    return await spawn(argv, "autopilot", env_extra or None)


async def api_autopilot(request: web.Request) -> web.Response:
    body = await request.json()
    action = body.get("action")
    if action == "stop":
        supervisor().disarm("stopped by hand")
        if not child_alive():
            return web.json_response({"ok": True, "note": "nothing running"})
        RUN["stopped"] = True
        log("[auto] stop requested — killing the process tree", "warn")
        await kill_tree(RUN["proc"])
        return web.json_response({"ok": True})
    if action != "start":
        return web.json_response({"ok": False, "error": "unknown action"}, status=400)
    _selected, _unknown, bad = bots_from_body(body)
    if bad:
        return web.json_response({"ok": False, "error": bad}, status=400)
    _cycles, bad_cycles = clean_cycles(body.get("cycles"))
    if bad_cycles:
        return web.json_response({"ok": False, "error": bad_cycles}, status=400)
    return web.json_response(await start_autopilot(body))


# ---------------------------------------------------------------------------
# supervisor — the unattended loop
# ---------------------------------------------------------------------------
def spec_from(body: dict) -> dict:
    """Normalise whatever the caller sent into the one spec the supervisor runs."""
    cfg = read_cfg()
    omega = cfg.get("omega") or {}
    icon_default, topics_default = brand_expectations(cfg)
    bots, _unknown = resolve_bots(body.get("bots"))
    return {
        "guild": "" if body.get("all") else str(body.get("guild") or ""),
        "all": bool(body.get("all")),
        "bots": bots,
        "bot_count": effective_bot_count(bots),
        "channels": clamp_or("channels", body.get("channels"), omega.get("channels")),
        "messages": clamp_or("messages_per_channel", body.get("messages"), omega.get("messages_per_channel")),
        "interval": clamp_interval(body.get("interval")),
        "cycles": max(0, _int_or(body.get("cycles"))),
        "retries": clamp_retries(body.get("retries")),
        "expect_name": body.get("expect_name") or "",
        # arm() refuses a non-boolean before this runs; anything that is not
        # literally True claims nothing rather than reading "false" as truthy.
        "expect_icon": body.get("expect_icon", icon_default) is True,
        "expect_topics": body.get("expect_topics", topics_default) is True,
        "egress": clean_egress(body.get("egress"))[0],
    }


async def api_supervisor(request: web.Request) -> web.Response:
    body = await request_body(request)
    action = (body or {}).get("action") or "status"
    sup = supervisor()

    if action == "status":
        return web.json_response({"ok": True, "supervisor": sup.snapshot(live_state())})

    if action == "arm":
        raw_spec = body.get("spec")
        if raw_spec and not isinstance(raw_spec, dict):
            return web.json_response({"ok": False, "error": "spec must be an object"}, status=400)
        spec_body = raw_spec or body
        _valid, unknown, bad = bots_from_body(spec_body)
        if bad:
            return web.json_response({"ok": False, "error": bad}, status=400)
        if "all" in spec_body and not isinstance(spec_body.get("all"), bool):
            return web.json_response({"ok": False, "error": "all must be true or false"}, status=400)
        for key in ("expect_icon", "expect_topics"):
            if key in spec_body and not isinstance(spec_body.get(key), bool):
                return web.json_response(
                    {"ok": False, "error": f"{key} must be true or false"}, status=400)
        _pool, bad_pool = clean_egress(spec_body.get("egress"))
        if bad_pool:
            return web.json_response({"ok": False, "error": bad_pool}, status=400)
        _cycles, bad_cycles = clean_cycles(spec_body.get("cycles"))
        if bad_cycles:
            return web.json_response({"ok": False, "error": bad_cycles}, status=400)
        if unknown:
            return web.json_response(
                {"ok": False, "error": f"unknown bot(s): {', '.join(unknown)}"}, status=400
            )
        spec = spec_from(spec_body)
        if not spec["bots"]:
            return web.json_response({"ok": False, "error": _no_bots_error([])}, status=400)
        if not spec["guild"] and not spec["all"]:
            return web.json_response({"ok": False, "error": "pick a server, or nuke all"}, status=400)
        if spec["guild"] and not guild_id_ok(spec["guild"]):
            # Arming against a string that is not an id costs a cycle, a retry
            # and a slice of the rate-limit budget to learn what the shape
            # already says — and the loop keeps paying it every interval.
            return web.json_response(
                {"ok": False, "error": "that server id is not a discord id"}, status=400)
        sup.arm(spec)
        await broadcast_state()
        if not child_alive():
            result = await start_autopilot({**spec, "cycles": sup.remaining()})
            if not result.get("ok"):
                sup.disarm("spawn refused")
                return web.json_response(result, status=400)
        return web.json_response({"ok": True, "supervisor": sup.snapshot(live_state())})

    if action == "disarm":
        sup.disarm("disarmed by hand")
        await broadcast_state()
        return web.json_response({"ok": True, "supervisor": sup.snapshot(live_state())})

    if action == "target":
        cycles, bad_cycles = clean_cycles(body.get("cycles"))
        if bad_cycles:
            return web.json_response({"ok": False, "error": bad_cycles}, status=400)
        sup.set_target(cycles or 0)
        await broadcast_state()
        return web.json_response({"ok": True, "supervisor": sup.snapshot(live_state())})

    if action == "retries":
        try:
            count = int(body.get("retries"))
        except BAD_NUMBER:
            # clamp_retries() would answer 20 for a typo and quietly replace a
            # budget the operator chose. Say the field is wrong instead.
            return web.json_response({"ok": False, "error": "retries must be a number"}, status=400)
        sup.set_retries(count)
        await broadcast_state()
        return web.json_response({"ok": True, "supervisor": sup.snapshot(live_state())})

    if action == "reset":
        sup.reset_counters()
        await broadcast_state()
        return web.json_response({"ok": True, "supervisor": sup.snapshot(live_state())})

    return web.json_response({"ok": False, "error": "unknown action"}, status=400)


async def supervisor_loop() -> None:
    """One hertz. Decide, spawn, and never let a dead child be the end of it."""
    last = ""
    held = False
    while True:
        await asyncio.sleep(1.0)
        sup = supervisor()
        try:
            if sup.state.get("restart") and child_alive():
                log("[SUP] restarting the run with the corrected budget", "warn")
                sup.state["restart"] = False
                sup.state["restart_pending"] = True
                sup.save()
                await kill_tree(RUN["proc"])
                continue
            action = sup.decide(time.time(), child_alive())
            if action != last:
                # The decision is what the shell renders: armed, waiting, done.
                # Push it the moment it changes so the switch never lies.
                last = action
                await broadcast_state()
            if action != "spawn":
                held = False
                continue
            if VERIFY["busy"]:
                # The run's own read-back is sampling the guild. Spawning into
                # it rewrites the room under the reader and stamps a badge for
                # a room that no longer exists. The next tick decides again.
                if not held:
                    held = True
                    log("[SUP] holding the spawn — a read-back is running")
                continue
            held = False
            result = await start_autopilot({**sup.state.get("spec", {}), "cycles": sup.remaining()})
            if not result.get("ok"):
                log(f"[SUP] spawn refused: {result.get('error')}", "bad")
                sup.state["next_at"] = time.time() + 15
                sup.save()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop outlives its own bugs
            log(f"[SUP] loop error: {type(exc).__name__}: {exc}", "bad")
            await asyncio.sleep(5)


# ---------------------------------------------------------------------------
# spec — a rough idea rewritten into something executable
# ---------------------------------------------------------------------------
PRESET_WORDS = {
    "safe": ("safe", 60, 3),
    "gentle": ("safe", 60, 3),
    "slow": ("safe", 60, 3),
    "fast": ("fast", 120, 6),
    "normal": ("fast", 120, 6),
    "default": ("fast", 120, 6),
    "extreme": ("extreme", 250, 10),
    "hard": ("extreme", 250, 10),
    "max": ("extreme", 250, 10),
    "push": ("push", 400, 20),
    "insane": ("push", 400, 20),
    "everything": ("push", 400, 20),
}

# The four numbers the engine reads for itself, with the exact range it pins
# them into (functions/omega.py `_int`). The API mirrors that table because a
# slider has to lie to nobody: storing 900 channels while omega runs 500 would
# make the panel and the run disagree, and only one of them is real.
COUNT_SPEC = {
    "channels": (250, 1, 500),
    "messages_per_channel": (10, 1, 100),
    "channel_concurrency": (16, 1, 40),
}

# Order matters — `ban` runs before `god` so a fresh admin grant cannot block it.
# Mirrors functions/omega.py DEFAULT_PHASES, which stays the authority; the tuple
# is duplicated here because importing that module pulls in discord.py at API
# start-up, and the control plane must come up without a gateway connection.
OMEGA_PHASES = (
    "rebrand",
    "invites",
    "roles",
    "emoji",
    "purge",
    "create",
    "flood",
    "webhooks",
    "threads",
    "ban",
    "god",
    "dm",
)


def clamp_count(key: str, value) -> int | None:
    """Coerce one omega count into the range the engine runs, or None if it is
    not a number. None is the signal to leave the stored value alone."""
    _default, low, high = COUNT_SPEC[key]
    try:
        number = int(value)
    except BAD_NUMBER:
        return None
    return max(low, min(number, high))


def clamp_or(key: str, *values) -> int:
    """First candidate that coerces, pinned into range; else the engine default.

    Used to read a stored config: a hand-edited `"channels": "lots"` should fall
    through to the next source rather than take the plane down.
    """
    for value in values:
        got = clamp_count(key, value)
        if got is not None:
            return got
    return COUNT_SPEC[key][0]


def clamp_interval(value, default: float = 120.0) -> float:
    """Seconds between cycles in a supervisor run. Below 5s the loop spends more
    time spawning than working; above an hour it is not a loop any more."""
    try:
        number = float(value)
    except BAD_NUMBER:
        return default
    return max(5.0, min(number, 3600.0))


def _int_or(value, default: int = 0) -> int:
    """An int from whatever a hand-typed field held, without taking the API down."""
    try:
        return int(value)
    except BAD_NUMBER:
        return default


def clean_cycles(value) -> tuple[int | None, str]:
    """A cycle target, or the reason it is not one. None means "not sent".

    ``_int_or`` answers 0 for junk and 0 means "until stopped", so a typo used
    to turn a bounded run into an open-ended one. A negative target is the same
    footgun from the other side: it clamps to 0 and runs forever.
    """
    if value is None:
        return None, ""
    try:
        number = int(value)
    except BAD_NUMBER:
        return None, "cycles must be a number"
    if number < 0:
        return None, "cycles must be 0 or more"
    return number, ""


def clean_egress(value) -> tuple[list[str], str]:
    """The proxy pool, or the reason it is not one.

    ``[str(p) for p in body.get("egress") or []]`` was the whole read: a number
    is not iterable (TypeError out of the arm route) and a dict quietly armed a
    pool made of its keys. Neither shape is a pool the operator meant.
    """
    if value is None:
        return [], ""
    if not isinstance(value, list):
        return [], "egress must be a list of proxy urls"
    pool: list[str] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (str, int, float)):
            return [], "every egress entry must be a proxy url"
        text = str(item).strip()
        if not text:
            return [], "every egress entry must be a proxy url"
        pool.append(text)
    return pool, ""


def clean_phases(value) -> list[str]:
    """Keep only phases the engine has, in the engine's order.

    Unknown names are dropped rather than saved: omega._phase_plan ignores them
    at load anyway, and a config that lists phases nobody runs is a lie the
    panel would render back as if it were configured.
    """
    if not isinstance(value, list):
        return []
    wanted = {str(item).strip().lower() for item in value if str(item).strip()}
    return [phase for phase in OMEGA_PHASES if phase in wanted]


def resolve_bots(selected) -> tuple[list[str], list[str]]:
    """Split requested keys into the ones the roster has and the ones it does not.

    Keys are positional (`b3` is the third token in the config), so a saved panel
    outlives a token edit easily. Dropping the dead key here is the difference
    between a run that does less than asked and an error that says so.
    """
    wanted = list(dict.fromkeys(str(key) for key in selected or []))
    known = {bot["key"] for bot in deploy.bot_roster(read_cfg())}
    return [key for key in wanted if key in known], [key for key in wanted if key not in known]


def bots_from_body(body: dict) -> tuple[list[str], list[str], str]:
    """(known, unknown, error) for a body's ``bots`` field.

    ``resolve_bots`` iterates whatever it is handed, so a string used to become
    one key per character and every one of them "unknown". A value that is not a
    list is a typo, and the caller says so instead of dropping the run.
    """
    raw = body.get("bots")
    if raw is not None and not isinstance(raw, list):
        return [], [], "bots must be a list"
    known, unknown = resolve_bots(raw)
    return known, unknown, ""


def effective_bot_count(selected: list[str]) -> int:
    """How many bots a run will actually use.

    An empty selection is not zero bots: the launcher falls back to every token
    the roster holds. The old ``max(1, len(bots))`` floor guessed at that, so a
    config with four tokens and nothing picked reported one bot in the spec and
    four in the run. Count the fallback instead of assuming it.
    """
    if selected:
        return len(selected)
    return len(deploy.bot_roster(read_cfg()))


def _no_bots_error(unknown: list[str]) -> str:
    if unknown:
        roster = [bot["key"] for bot in deploy.bot_roster(read_cfg())]
        return f"no matching bot: {', '.join(unknown)} not in roster ({', '.join(roster) or 'empty'})"
    return "pick at least one bot"


def _flag(body: dict, key: str, default: bool = False):
    """A JSON flag, or None when the caller sent something that is not one.

    `bool("false")` is True. A string flag used to select the opposite of what
    it said: a preview marked ``attach: "false"`` still attached the pooled
    file, and a read-back marked ``expect_icon: "false"`` still failed a guild
    for a missing icon. The panel sends real booleans; anything else is a
    malformed request and is refused by name, the way ``all`` already was.
    """
    if key not in body:
        return default
    value = body.get(key)
    return value if isinstance(value, bool) else None


def build_spec(text: str) -> dict:
    """Rewrite a sentence into the exact shape the engine takes.

    Deliberately deterministic: the same words always produce the same spec, so
    a run is reproducible from the line that started it.
    """
    raw = (text or "").strip()
    low = raw.lower()
    state = STATE.get("data") or {}
    panel = deploy.read_panel(config_path())
    guilds = _guild_rows(state)
    roster = deploy.bot_roster(read_cfg())

    intent = "nuke"
    if any(word in low for word in ("stop", "halt", "kill it", "cancel")):
        intent = "stop"
    elif any(word in low for word in ("auto", "loop", "forever", "repeat", "cycle", "until i")):
        intent = "autopilot"

    guild = ""
    for row in guilds:
        name = (row.get("name") or "").lower()
        if name and name in low:
            guild = row["id"]
            break
    if not guild:
        for row in guilds:
            if any(token and token in low for token in (row.get("name") or "").lower().split()):
                guild = row["id"]
                break
    if not guild:
        digits = re.findall(r"\b(\d{15,20})\b", low)
        if digits:
            guild = digits[0]
    scope_all = any(word in low for word in (" all", "every server", "everything", "all servers"))

    bots = [bot["key"] for bot in roster if bot["key"].lower() in low]
    if not bots:
        bots = [bot["key"] for bot in roster if (bot.get("name") or "").lower() in low]
    if not bots:
        keys = {bot["key"] for bot in roster}
        bots = [str(k) for k in panel.get("selected") or [] if str(k) in keys]
    if not bots:
        bots = [bot["key"] for bot in roster]

    # Order of authority: a number typed in the sentence beats a preset word,
    # which beats the live config. The engine resolves its own counts from
    # omega at run time (see api_nuke), so seeding the spec from omega here is
    # what keeps the preview and the actual run reporting the same numbers.
    omega_cfg = read_cfg().get("omega") or {}
    icon_default, topics_default = brand_expectations(read_cfg())
    preset_key = "config"
    channels = clamp_or("channels", omega_cfg.get("channels"))
    messages = clamp_or("messages_per_channel", omega_cfg.get("messages_per_channel"))
    channels_source = messages_source = "config"
    for word, preset in PRESET_WORDS.items():
        if word in low:
            preset_key, channels, messages = preset
            channels_source = messages_source = "preset"
            break
    channel_hit = re.search(r"(\d{1,4})\s*(?:channels|chans|ch)", low)
    if channel_hit:
        channels = clamp_or("channels", channel_hit.group(1))
        channels_source = "text"
    message_hit = re.search(r"(\d{1,3})\s*(?:messages|msgs|msg)", low)
    if message_hit:
        messages = clamp_or("messages_per_channel", message_hit.group(1))
        messages_source = "text"

    cycles = 0
    cycle_hit = re.search(r"(\d{1,4})\s*(?:cycles?|rounds?|passes|times)\b", low)
    if cycle_hit:
        cycles = max(1, int(cycle_hit.group(1)))
    elif intent == "autopilot" and not any(word in low for word in ("forever", "until", "nonstop", "non-stop")):
        cycles = 10

    interval = clamp_interval(None)
    interval_hit = re.search(
        r"every\s*(\d{1,4})\s*(seconds|second|secs|sec|minutes|minute|mins|min|s)?", low
    )
    if interval_hit:
        value = float(interval_hit.group(1))
        unit = (interval_hit.group(2) or "s").lower()
        interval = clamp_interval(value * 60 if unit.startswith("min") else value)

    target_name = next((row["name"] for row in guilds if row["id"] == guild), "")
    scope = "every server the fleet is in" if scope_all or not guild else target_name or guild

    spec = {
        "intent": intent,
        "guild": "" if (scope_all or not guild) else guild,
        "all": bool(scope_all or not guild),
        "bots": bots,
        "bot_count": effective_bot_count(bots),
        "channels": channels,
        "messages": messages,
        "channels_source": channels_source,
        "messages_source": messages_source,
        "cycles": cycles,
        "interval": interval,
        "preset": preset_key,
        "phases": clean_phases(omega_cfg.get("phases")) or list(OMEGA_PHASES),
        "expect_name": "",
        "expect_icon": icon_default,
        "expect_topics": topics_default,
    }

    bot_count = effective_bot_count(bots)
    per_cycle = bot_count * channels * messages
    if intent == "stop":
        summary = "stop the active run and disarm the supervisor"
        next_move = "nothing else needed — the tree dies with the run"
    elif intent == "autopilot":
        goal = f"{cycles} cycle{'s' if cycles != 1 else ''}" if cycles else "until stopped"
        summary = (
            f"loop {goal} against {scope} with {bot_count} bot(s) · "
            f"{channels} channels × {messages} msg = {per_cycle:,} pings per cycle · "
            f"{interval:.0f}s between cycles"
        )
        next_move = "arm the supervisor so it restarts itself if it dies"
    else:
        summary = (
            f"one pass against {scope} with {bot_count} bot(s) · "
            f"{channels} channels × {messages} msg = {per_cycle:,} pings"
        )
        next_move = "send it, then read the pings line in the log"

    spec["summary"] = summary
    spec["next_move"] = next_move
    spec["per_cycle"] = per_cycle
    return spec


async def api_spec(request: web.Request) -> web.Response:
    body = await request.json()
    raw = body.get("text")
    if not isinstance(raw, str):
        return web.json_response({"ok": False, "error": "text must be a string"}, status=400)
    text = raw.strip()
    if not text:
        return web.json_response({"ok": False, "error": "say what you want built"}, status=400)
    if not STATE.get("data"):
        try:
            await hydrate()
        except Exception:  # noqa: BLE001 - a spec without inventory is still a spec
            pass
    spec = build_spec(text)
    log(f"[spec] {text} → {spec['summary']}", "info")
    return web.json_response({"ok": True, "spec": spec})


async def api_stop(request: web.Request) -> web.Response:
    supervisor().disarm("stop pressed")
    if not child_alive():
        return web.json_response({"ok": True, "note": "nothing running"})
    RUN["stopped"] = True
    log("[run] stop requested — killing the process tree", "warn")
    await kill_tree(RUN["proc"])
    return web.json_response({"ok": True})


async def api_log(request: web.Request) -> web.Response:
    """The ring after a cursor. ``since`` is a sequence number, not a free field.

    A hand-typed or stale ``since=abc`` used to raise inside the handler and
    come back as a 500, which reads as "the panel is broken" when the log is
    fine. Junk is a 400 that says so; a negative cursor is before the start of
    time, so it means "everything" and floors at 0.
    """
    raw = request.query.get("since")
    since = 0
    if raw not in (None, ""):
        try:
            since = int(raw)
        except BAD_NUMBER:
            return web.json_response({"ok": False, "error": "since must be a number"}, status=400)
        since = max(0, since)
    rows = [row for row in LOG if row["seq"] > since]
    return web.json_response({"ok": True, "rows": rows, "seq": _seq})


async def api_log_export(request: web.Request) -> web.Response:
    """The whole ring as one downloadable file.

    The browser has only seen the lines that arrived while it was open; this is
    what a session actually printed, including the start-up it missed. UTC
    stamps in front so the file can be lined up with a Discord audit log.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    lines = [
        time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(row["ts"])) + "  "
        + f"{row['level']:<5} {row['text']}"
        for row in LOG
    ]
    body = "\n".join(lines) + ("\n" if lines else "")
    return web.Response(
        text=body,
        content_type="text/plain",
        charset="utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="nukecord-{stamp}.log"',
            "Cache-Control": "no-store",
        },
    )


async def api_stream(request: web.Request) -> web.StreamResponse:
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )
    await response.prepare(request)
    queue: asyncio.Queue = asyncio.Queue(maxsize=2000)
    CLIENTS.add(queue)
    try:
        backlog = list(LOG)[-300:]
        for row in backlog:
            await response.write(f"data: {json.dumps(row)}\n\n".encode())
        await response.write(b": ready\n\n")
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                await response.write(b": ping\n\n")
                continue
            await response.write(f"data: {json.dumps(item)}\n\n".encode())
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        CLIENTS.discard(queue)
    return response


async def api_metrics(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "metrics": METRICS, "run": run_snapshot()})


async def request_body(request: web.Request) -> dict:
    """The request's JSON object, or an empty dict when there is no body.

    The old ``await request.json() if request.can_read_body else {}`` pattern
    reads aiohttp's payload state, and the app-wide guard has already consumed
    the payload by the time a handler runs — so ``can_read_body`` was False and
    every such handler silently acted on an empty body. Check the headers
    instead; aiohttp caches the bytes, so ``request.json()`` still returns the
    object the client sent.
    """
    chunked = "chunked" in (request.headers.get("Transfer-Encoding") or "").lower()
    if not (request.content_length or chunked):
        return {}
    body = await request.json()
    return body if isinstance(body, dict) else {}


@web.middleware
async def json_body_guard(request: web.Request, handler):
    """A body that is not a JSON object is a 400, never a 500 with a traceback.

    Every POST route starts with ``await request.json()`` and then reads keys
    off the result. A client that sends text/plain, an empty body or a
    truncated payload raised the decode error straight out of the handler; a
    client that sends valid JSON that is not an object (``[]``, ``"x"``, ``7``)
    raised AttributeError on the first ``body.get``. Both were "500 Internal
    Server Error" and a stack trace for what is only a malformed request.

    Worse than the 500: ``body or {}`` in the routes that use it turned a JSON
    array or null into an empty dict, so ``POST /api/verify []`` ran a real
    read-back and ``POST /api/preview []`` sent a real message. The body is
    checked once, before any handler can act on it.

    The check is not conditional on ``Content-Type``. A ``fetch()`` with a
    string body sends ``text/plain``, and keying the guard off the header let
    exactly that request through to the handler - 23 of 48 junk posts answered
    500 on the built app. The payload decides, not the label the client put on
    it.
    """
    # The body is parsed whatever the client declared. A browser that posts
    # `[]` with no Content-Type (fetch does exactly that for a string body)
    # used to skip this block, reach the handler, and raise AttributeError on
    # the first `body.get` - a 500 for a malformed request. Whether the header
    # says json or not, the payload has to be an object or it goes no further.
    if request.method in {"POST", "PUT", "PATCH"} and request.can_read_body:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ContentTypeError):
            return web.json_response({"ok": False, "error": "body must be JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response(
                {"ok": False, "error": "body must be a JSON object"}, status=400)
    try:
        return await handler(request)
    except (json.JSONDecodeError, ContentTypeError):
        return web.json_response({"ok": False, "error": "body must be JSON"}, status=400)


def build_app() -> web.Application:
    app = web.Application(client_max_size=12 * 1024 * 1024, middlewares=[json_body_guard])
    # Dev layout: web/ui beside web/server. Packaged layout: ui/ beside the
    # server under the app root the shell exported.
    ui = ROOT / "ui"
    if not ui.is_dir():
        ui = Path(__file__).resolve().parent.parent / "ui"

    async def index(request: web.Request) -> web.FileResponse:
        return web.FileResponse(ui / "index.html")

    app.add_routes(
        [
            web.get("/api/health", api_health),
            web.get("/api/state", api_state),
            web.post("/api/panel", api_panel),
            web.post("/api/tokens", api_tokens),
            web.post("/api/settings", api_settings),
            web.get("/api/media", api_media),
            web.post("/api/media", api_media),
            web.delete("/api/media", api_media),
            web.get("/api/media/raw", api_media_raw),
            web.post("/api/media/fetch", api_media_fetch),
            web.post("/api/preview", api_preview),
            web.post("/api/content", api_content),
            web.post("/api/brand", api_brand),
            web.get("/api/brand", api_brand_pull),
            web.get("/api/settings/guild", api_guild_settings),
            web.post("/api/settings/guild", api_guild_settings),
            web.post("/api/nuke", api_nuke),
            web.get("/api/modules", api_modules),
            web.post("/api/module", api_module),
            web.post("/api/bots", api_bots),
            web.post("/api/autopilot", api_autopilot),
            web.post("/api/supervisor", api_supervisor),
            web.post("/api/spec", api_spec),
            web.post("/api/verify", api_verify),
            web.post("/api/verify_all", api_verify_all),
            web.post("/api/stop", api_stop),
            web.get("/api/log", api_log),
            web.get("/api/log/export", api_log_export),
            web.get("/api/stream", api_stream),
            web.get("/api/metrics", api_metrics),
        ]
    )
    if ui.is_dir():
        # Explicit index before the static mount: show_index=True renders a
        # directory listing at "/", not the shell.
        app.router.add_get("/", index)
        app.router.add_static("/", ui, show_index=False)
    return app


def _pid_alive(pid: int) -> bool:
    """Whether a pid belongs to a running process. Never signals it."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # it exists, it just is not ours
    import ctypes
    from ctypes import wintypes

    lib = _kernel32()
    handle = lib.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        # 87 is ERROR_INVALID_PARAMETER, which is how Windows says "no such
        # process"; anything else (5, access denied) is a live pid.
        return ctypes.get_last_error() != 87
    try:
        code = wintypes.DWORD()
        if not lib.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        lib.CloseHandle(handle)


async def panel_watchdog() -> None:
    """Exit when the window that owns this engine is gone.

    Electron kills the backend on a clean quit. A hard kill - Task Manager, a
    crash, an updater replacing files - closes no pipes and runs no code, and
    the engine then sits there serving a window nobody can see, with a module
    still holding a gateway session. The panel pid comes in through the
    environment, and the process exit is what closes the job handle that takes
    the module down with it.
    """
    pid = 0
    try:
        pid = int(os.environ.get("NUKECORD_PANEL_PID") or 0)
    except ValueError:
        pid = 0
    if not pid:
        return
    while True:
        await asyncio.sleep(3)
        if _pid_alive(pid):
            continue
        log("[panel] the window is gone - shutting the engine down", "warn")
        try:
            await kill_tree(RUN.get("proc"))
        except Exception:  # noqa: BLE001 - leaving is the point
            pass
        # _exit, not sys.exit: the point is to be gone before the next tick of
        # anything that might hold a socket open.
        os._exit(0)


def prune_temp_tokens() -> None:
    """Delete the token copies this panel used to leave in %TEMP%.

    ``web_autopilot_cfg.json`` held every live bot token and sat in the system
    temp folder until something swept it — surviving an uninstall of the app
    that wrote it. The copy lives in the profile directory now; this removes
    the one an older build left behind.
    """
    for name in ("web_autopilot_cfg.json", "nukecord_autopilot_cfg.json"):
        try:
            (TEMP / name).unlink(missing_ok=True)
        except OSError:
            pass


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    interrupted = mark_interrupted_runs()
    if interrupted:
        log(f"[history] {interrupted} run(s) interrupted by a restart", "warn")
    ensure_config()
    prune_temp_tokens()
    runner = web.AppRunner(build_app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, args.host, args.port)
    await site.start()
    if not runner.addresses:
        raise RuntimeError("the api bound no address")
    port = runner.addresses[0][1]
    print(f"NUKECORD_PORT={port}", flush=True)
    log(f"[api] listening on http://{args.host}:{port}", "good")
    asyncio.create_task(metrics_ticker())
    asyncio.create_task(supervisor_loop())
    asyncio.create_task(panel_watchdog())
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
