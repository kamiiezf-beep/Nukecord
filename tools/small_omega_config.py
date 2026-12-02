"""Clone the live config with a small omega block, for a bounded live test.

Omega reads its budgets from ``config["omega"]`` rather than from environment
fields, so the only way to keep a live run small is to hand the launcher a
config whose omega block is small. Everything else — tokens, message pools,
speed — is copied untouched.
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from paths import conf_dir  # noqa: E402

OUT = pathlib.Path.home() / "AppData" / "Local" / "Temp" / "opencode" / "config-omega.json"
SMALL = {
    "channels": 20,
    "channel_concurrency": 8,
    "messages_per_channel": 2,
    "webhook_messages_per_channel": 3,
    "webhooks": 1,
    "threads_per_channel": 0,
    "thread_budget": 0,
    "roles_to_create": 1,
    "flood_concurrency": 16,
    "ban_members": False,
    "mass_dm": False,
    "god_role": True,
    "autonuke": False,
    "leave_after": False,
}


def main() -> int:
    cfg = json.loads((conf_dir() / "config.json").read_text(encoding="utf-8"))
    omega = dict(cfg.get("omega") or {})
    omega.update(SMALL)
    cfg["omega"] = omega
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"wrote {OUT} — omega={json.dumps(omega)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
