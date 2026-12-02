"""
media.py — attachments for the message phases.

A flood of text is half a nuke: the things people actually look at in a
wrecked server are the images. This module turns the ``media`` list in
config.json — https URLs, or filenames living in ``<config dir>/media`` — into
``discord.File`` objects for the flood, webhook and thread phases, and the
``omega.attach_every`` knob decides how often one rides along.

Everything is bounded on the way in: extension whitelist, 8 MiB per file, 20 s
per download, 25 refs, and a hard cap on the total pool. A broken URL is one
skipped attachment, never a stalled phase.

Resolution order for a ref: absolute path, then a path relative to the config
directory, then a filename in the media directory.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import time
from pathlib import Path
from urllib.parse import unquote

import aiohttp
import discord

from core import NUMBER_ERRORS, log
from settings import load_config

TAG = "[MEDIA]"

MAX_BYTES = 8 * 1024 * 1024
MAX_REFS = 25
TIMEOUT_SECONDS = 20.0
POOL_CHAR_CAP = 64 * 1024 * 1024

# The whole pool, not one file. MAX_REFS refs at 20 s each is eight minutes of
# silence before a phase sends anything, and a host that accepts the connection
# and then trickles is the usual way that happens. Whatever resolved inside the
# budget rides along; the rest is logged and skipped. The refs that did not make
# it are remembered, so the next phase does not stand in the same queue.
POOL_SECONDS = 60.0

# Discord renders these inline; anything else is either rejected at upload or
# shows as a paperclip, which is not why the file is here.
EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif",
    ".mp4", ".mov", ".webm",
    ".mp3", ".ogg", ".wav",
}

SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")

# Files arrive from the wild named by whoever saved them: a JPEG called
# 240.png is common and Discord labels the upload image/jpeg while the
# filename still says png. A wrong extension is a preview that can fail in
# some clients, so the bytes get the last word.
_MAGIC = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"BM", ".bmp"),
    (b"OggS", ".ogg"),
    (b"ID3", ".mp3"),
    (b"\x1aE\xdf\xa3", ".webm"),
)
_ALIASES = {".jpeg": ".jpg", ".jpe": ".jpg"}


def _sniff(data: bytes) -> str:
    """The suffix the bytes actually are, or "" when the type is not one we send."""
    head = data[:16]
    if head[4:12] in (b"ftypmp42", b"ftypisom", b"ftypM4V "):
        return ".mp4"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ".wav"
    for magic, suffix in _MAGIC:
        if head.startswith(magic):
            return suffix
    return ""


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------
def config_dir() -> Path:
    """The directory the running config lives in, wherever it was launched from."""
    override = os.environ.get("NUKECORD_CONF") or os.environ.get("NUKECORD_DATA")
    if override:
        return Path(override)
    config_path = os.environ.get("CONFIG_PATH")
    if config_path:
        return Path(config_path).resolve().parent
    return Path.cwd() / "NukeBotConfig"


def media_dir() -> Path:
    return config_dir() / "media"


def _local_path(ref: str) -> Path | None:
    """Where a bare filename points, or None for an https ref."""
    if not ref or "://" in ref:
        return None
    candidate = Path(ref)
    if candidate.is_absolute():
        return candidate
    first = config_dir() / candidate
    if first.is_file():
        return first
    return media_dir() / candidate


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------
def _config() -> dict:
    cfg = load_config()
    return cfg if isinstance(cfg, dict) else {}


def _omega(cfg: dict | None = None) -> dict:
    block = (cfg or _config()).get("omega")
    return block if isinstance(block, dict) else {}


def attach_every() -> int:
    """One attachment every N messages. 0 disables, 1 is every message."""
    try:
        value = int(_omega().get("attach_every", 0))
    except NUMBER_ERRORS:
        # Infinity is valid JSON, parses to inf, and int(inf) is OverflowError.
        return 0
    return max(0, min(value, 100))


def refs() -> list[str]:
    """Configured refs first, then whatever was dropped into the media dir."""
    cfg = _config()
    listed = cfg.get("media") if isinstance(cfg.get("media"), list) else []
    out: list[str] = []
    for item in listed:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    folder = media_dir()
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix.lower() in EXTS and path.name not in out:
                out.append(path.name)
    return out[:MAX_REFS]


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------
_CACHE: dict[str, tuple[bytes, str]] = {}
_POOL: list[tuple[bytes, str]] = []
_POOL_KEY: tuple[str, ...] = ()
_CURSOR = 0


def _name_for(ref: str, fallback: str = "attachment.bin") -> str:
    raw = unquote(ref.split("?", 1)[0].split("#", 1)[0].rstrip("/"))
    name = SAFE_NAME.sub("_", os.path.basename(raw)).strip(" .") or fallback
    suffix = Path(name).suffix.lower()
    if suffix not in EXTS:
        name = f"{name}.png" if not suffix else f"{Path(name).stem}.png"
    return name[:100]


def _accept(name: str, data: bytes) -> tuple[bytes, str] | None:
    suffix = Path(name).suffix.lower()
    if suffix not in EXTS:
        return None
    if not data or len(data) > MAX_BYTES:
        return None
    real = _sniff(data)
    if real and _ALIASES.get(suffix, suffix) != real:
        # Keep the stem, take the suffix from the bytes. "240.png" that is
        # really a JPEG goes out as "240.jpg" and previews everywhere.
        fixed = f"{Path(name).stem[:95]}{real}"
        log(TAG, f"{name}: bytes are {real[1:]}, sending as {fixed}")
        name = fixed
    return data, name


async def _read_local(path: Path) -> tuple[bytes, str] | None:
    try:
        if not path.is_file():
            # Naming the path is the whole fix: the operator can see which
            # folder the engine looked in and drop the file there.
            log(TAG, f"{path.name}: not found at {path}, skipped")
            return None
        if path.stat().st_size > MAX_BYTES:
            log(TAG, f"{path.name}: over {MAX_BYTES // (1024 * 1024)} MiB, skipped")
            return None
        data = await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        log(TAG, f"{path.name}: {exc}")
        return None
    return _accept(path.name, data)


async def _read_remote(session: aiohttp.ClientSession, ref: str) -> tuple[bytes, str] | None:
    try:
        async with session.get(ref) as response:
            if response.status != 200:
                log(TAG, f"{ref}: HTTP {response.status}, skipped")
                return None
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.content.iter_chunked(64 * 1024):
                total += len(chunk)
                if total > MAX_BYTES:
                    log(TAG, f"{ref}: over {MAX_BYTES // (1024 * 1024)} MiB, skipped")
                    return None
                chunks.append(chunk)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        log(TAG, f"{ref}: {type(exc).__name__}, skipped")
        return None
    name = _name_for(ref)
    header = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
    # A URL with no usable extension gets one from the server's content type
    # rather than being thrown away: CDNs serve plenty of images without one.
    if Path(name).suffix.lower() not in EXTS:
        guessed = {
            "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
            "image/webp": ".webp", "video/mp4": ".mp4", "video/webm": ".webm",
            "audio/mpeg": ".mp3",
        }.get(header)
        if guessed:
            name = f"{Path(name).stem or 'attachment'}{guessed}"
    return _accept(name, b"".join(chunks))


async def load_ref(session: aiohttp.ClientSession, ref: str) -> tuple[bytes, str] | None:
    """One ref -> bytes, whichever side of the pool it lives on.

    Shared by the pool loader and the panel's single-message preview, so a file
    that previews is by definition a file the engine can send.
    """
    text = str(ref or "").strip()
    if not text:
        return None
    if "://" in text:
        return await _read_remote(session, text)
    path = _local_path(text)
    if path is None:
        return None
    return await _read_local(path)


async def load_pool() -> list[tuple[bytes, str]]:
    """Resolve every ref once per process and remember it.

    Called at the top of each phase that sends; the second call is a tuple
    comparison, so a 3-second flood does not re-download 8 MiB of images.
    """
    global _POOL, _POOL_KEY
    wanted = tuple(refs())
    if wanted == _POOL_KEY:
        return _POOL
    loaded: list[tuple[bytes, str]] = []
    total = 0
    deadline = time.monotonic() + POOL_SECONDS
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
    # trust_env keeps the fleet's proxy configuration working for media exactly
    # as it does for the Discord connection itself.
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        for index, ref in enumerate(wanted):
            cached = _CACHE.get(ref)
            if cached is None:
                left = deadline - time.monotonic()
                if left <= 0.05:
                    log(TAG, f"pool budget spent at ref {index + 1}/{len(wanted)} — "
                             f"sending what loaded")
                    break
                local = _local_path(ref)
                read = (
                    _read_local(local) if local is not None
                    else _read_remote(session, ref)
                )
                try:
                    cached = await asyncio.wait_for(read, left)
                except TimeoutError:
                    log(TAG, f"{ref}: cut at the {POOL_SECONDS:g}s pool budget")
                    break
                if cached is not None:
                    _CACHE[ref] = cached
            if cached is None:
                continue
            if total + len(cached[0]) > POOL_CHAR_CAP:
                log(TAG, f"pool is at its {POOL_CHAR_CAP // (1024 * 1024)} MiB cap, stopping")
                break
            total += len(cached[0])
            loaded.append(cached)
    _POOL = loaded
    _POOL_KEY = wanted
    if loaded:
        scale = f"{total // 1024} KiB" if total >= 1024 else f"{total} B"
        log(TAG, f"{len(loaded)} attachment(s) ready · {scale}")
    elif wanted:
        log(TAG, f"nothing usable in {len(wanted)} ref(s)")
    return _POOL


def available() -> int:
    return len(_POOL)


def next_file() -> discord.File | None:
    """A fresh File for one send. discord.File is single-use, so always new."""
    global _CURSOR
    if not _POOL:
        return None
    data, name = _POOL[_CURSOR % len(_POOL)]
    _CURSOR = (_CURSOR + 1) % max(1, len(_POOL))
    return discord.File(io.BytesIO(data), filename=name)


def reset() -> None:
    """Drop the cache. Tests use this; the engine never needs to."""
    global _POOL, _POOL_KEY, _CURSOR
    _POOL, _POOL_KEY, _CURSOR = [], (), 0
    _CACHE.clear()
