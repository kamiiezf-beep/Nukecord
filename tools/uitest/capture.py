"""Capture a real /api/state and scrub it into a committed fixture.

    python tools/uitest/capture.py            # from the dev backend on :8765

Why capture instead of hand-writing: the UI reads about twenty fields across five
nested objects, and a hand-written fixture drifts the moment app.py changes. This
one is whatever the live server actually returned, with every secret replaced.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "state.json"
SOURCE = "http://127.0.0.1:8765/api/state"

# Anything that authenticates is replaced, not masked: a fixture is committed.
SECRET_FIELDS = ("token", "tokens")


def scrub(node):
    if isinstance(node, list):
        return [scrub(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key in SECRET_FIELDS:
            out[key] = "<redacted>" if isinstance(value, str) else []
        else:
            out[key] = scrub(value)
    return out


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else SOURCE
    with urllib.request.urlopen(url, timeout=120) as response:
        payload = json.loads(response.read().decode("utf-8"))

    payload = scrub(payload)
    # A live elapsed time would make the fixture change every capture.
    if isinstance(payload.get("run"), dict):
        payload["run"]["started"] = 0.0
        payload["run"]["elapsed"] = 0.0
    payload["hydrated_at"] = 1_800_000_000.0

    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"wrote {OUT} — {len(payload.get('bots') or [])} bots, "
          f"{len(payload.get('guilds') or [])} guilds, "
          f"{len(payload.get('accounts') or [])} accounts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
