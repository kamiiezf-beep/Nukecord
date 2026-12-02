"""
paths.py — where the config lives, decided once.

A packaged build ships its code read-only under `resources/`, so the shell
relocates the mutable files to APPDATA and names that directory in
NUKECORD_CONF. A plain checkout keeps using `NukeBotConfig/` beside the source.

Every tool that reads config.json, harvest.json, sandbox_lock.json or the media
cache has to answer this the same way, or one of them reports an empty fleet
while the panel next to it lists four bots. `deploy.py`, `fleet.py` and
`invite.py` each carried their own copy of the rule; this is the one copy.

    NUKECORD_CONF / NUKECORD_DATA     explicit directory, wins outright
    CONFIG_PATH                      the file was overridden, use its parent
    <checkout>/NukeBotConfig         nothing set: the checkout's own directory

Read at call time, not import time: a tool may set the variable before it reads.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def conf_dir() -> Path:
    """The directory holding config.json, harvest.json and the media cache."""
    override = os.environ.get("NUKECORD_CONF") or os.environ.get("NUKECORD_DATA")
    if override:
        return Path(override)
    cfg = os.environ.get("CONFIG_PATH")
    if cfg:
        return Path(cfg).resolve().parent
    return ROOT / "NukeBotConfig"


def text(value: object) -> str:
    """Any JSON value as a stripped string.

    The config files are hand-editable, so a token can arrive as a number and a
    name as a list. `.strip()` on either used to raise from the one path that
    decides what the fleet even is; here a junk value becomes an empty string
    the caller can refuse by name.
    """
    return str(value if value is not None else "").strip()


def object_of(path: Path) -> dict:
    """The JSON object in a file, or {}. Never raises: a half-edited file is {}."""
    try:
        # utf-8-sig: an editor that writes a BOM must not read as an empty fleet.
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def dicts(value: object) -> list[dict]:
    """The dict rows of a JSON array, skipping anything else."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []
