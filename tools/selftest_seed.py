"""Offline check that the installer ships a clean seed, never the operator's live config.

The packaged build copies a seed config into ``%APPDATA%\\Nukecord\\config.json``
on first launch. That seed used to be the developer's own live config, which
meant every download carried their bot tokens, their operator token and their
local file paths. This suite fails the build if that regresses.

No server, no network, no token use — it reads files on disk.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ELECTRON = ROOT / "web" / "electron"
SEED = ELECTRON / "seed" / "config.json"
PACKAGE = ELECTRON / "package.json"

fails = 0


def check(name, ok, detail=""):
    global fails
    if ok:
        print(f"  ok   {name}")
    else:
        fails += 1
        print(f"  FAIL {name}{' - ' + detail if detail else ''}")


print("=== the seed exists and parses ===")
check("seed/config.json is present", SEED.is_file(), str(SEED))
if not SEED.is_file():
    print(f"\n1 failure(s)")
    sys.exit(1)

seed = json.loads(SEED.read_text(encoding="utf-8"))
check("it is a JSON object", isinstance(seed, dict), type(seed).__name__)

print("=== no credential survives in the seed ===")
check("root token is empty", seed.get("token", "") == "", repr(seed.get("token", ""))[:40])
check("no bot cards", seed.get("bots") == [], repr(seed.get("bots"))[:60])
panel = seed.get("panel") or {}
check("panel account is empty", panel.get("account", "") == "", repr(panel.get("account", ""))[:40])
check("panel token list is empty", panel.get("tokens") == [], repr(panel.get("tokens"))[:60])

print("=== no operator path leaks into the seed ===")
for key in ("server_icon_path", "server_banner_path", "server_splash_path"):
    check(f"{key} is empty", seed.get(key, "") == "", repr(seed.get(key, ""))[:60])

text = SEED.read_text(encoding="utf-8")
check("no drive letter anywhere", ":\\" not in text and ":/" not in text)
check("no token-shaped string", "." not in text.replace("config.json", "") or "MT" not in text)

print("=== the seed is the file the installer actually ships ===")
pkg = json.loads(PACKAGE.read_text(encoding="utf-8"))
resources = pkg.get("build", {}).get("extraResources", [])
sources = [str(entry.get("from", "")) for entry in resources]
check("seed/config.json is an extraResource", "seed/config.json" in sources, str(sources))
check("seed/media is an extraResource", "seed/media" in sources, str(sources))
check("the live config is not an extraResource",
      not any("NukeBotConfig" in source for source in sources), str(sources))

print("=== the seed is shaped like a config the engine can read ===")
check("speed_preset is a real preset",
      seed.get("speed_preset") in ("normal", "fast", "max"), repr(seed.get("speed_preset")))
check("channel_count is in range",
      isinstance(seed.get("channel_count"), int) and 1 <= seed["channel_count"] <= 250,
      repr(seed.get("channel_count")))
omega = seed.get("omega") or {}
check("omega is an object", isinstance(omega, dict))
check("omega.channels is in range",
      isinstance(omega.get("channels"), int) and 1 <= omega["channels"] <= 500,
      repr(omega.get("channels")))
check("omega phases are a list", isinstance(omega.get("phases"), list), type(omega.get("phases")).__name__)
check("messages_per_channel is in range",
      isinstance(omega.get("messages_per_channel"), int) and 1 <= omega["messages_per_channel"] <= 100,
      repr(omega.get("messages_per_channel")))
check("channel_messages has content", isinstance(seed.get("channel_messages"), list)
      and len(seed["channel_messages"]) >= 1, repr(seed.get("channel_messages"))[:60])
modules = seed.get("modules") or {}
check("every module is off by default", all(value is False for value in modules.values()),
      str(modules))
check("all ten modules are named", len(modules) == 10, str(len(modules)))

print("=== the example config is a template, not somebody's setup ===")
EXAMPLE = ROOT / "NukeBotConfig.example.json"
check("NukeBotConfig.example.json is present", EXAMPLE.is_file(), str(EXAMPLE))
if EXAMPLE.is_file():
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    check("its tokens are placeholders",
          all("YOUR_" in str(card.get("token", "")) for card in example.get("bots") or []),
          str([card.get("token", "")[:12] for card in example.get("bots") or []]))
    check("it carries no application ids",
          all(card.get("application_id", "") == "" for card in example.get("bots") or []),
          str([card.get("application_id") for card in example.get("bots") or []]))
    example_panel = example.get("panel") or {}
    check("its panel selection is empty", example_panel.get("selected") == [],
          repr(example_panel.get("selected"))[:60])
    example_modules = example.get("modules") or {}
    check("it names the same modules as the seed",
          sorted(example_modules) == sorted(modules),
          f"{sorted(example_modules)} vs {sorted(modules)}")
    check("every key the seed has, the example has",
          set(seed) <= set(example), str(sorted(set(seed) - set(example))))

print()
if fails:
    print(f"{fails} failure(s)")
    sys.exit(1)
print("seed is clean")
sys.exit(0)
