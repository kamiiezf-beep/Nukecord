import json
import os
import random
import sys

def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        # PyInstaller creates a temp folder and stores path in _MEIPASS
        base_path = sys._MEIPASS
    except Exception:
        # Running in a normal Python environment
        base_path = os.path.abspath(".") # Assumes script is run from project root

    return os.path.join(base_path, relative_path)

FUNCTIONS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(FUNCTIONS_DIR)
CONFIG_PATH = os.path.join(ROOT_DIR, "config.json")


# A config file is written by the panel, but it is also a file an operator can
# open in Notepad. `json.load` will happily return a list, a string or a number
# for a file that is valid JSON and not an object, and every reader below then
# calls `.get` on it: `TOKEN = get_token()` runs at import, so one stray bracket
# would stop every module before it started. Everything that reaches a reader is
# an object or nothing.
def _as_object(value):
    return value if isinstance(value, dict) else {}


# `int(1e400)` is `OverflowError`, not `ValueError`, and JSON has no infinity
# literal to reject: `{"messages_per_channel": 1e400}` parses to `inf` and lands
# in the same clamp. Same tuple the web server uses for its own numeric guards.
NUMBER_ERRORS = (TypeError, ValueError, OverflowError)


def _clamp_int(value, minimum: int, maximum: int):
    """`value` as an int inside [minimum, maximum], or None when it is not one.

    None means "this source had no usable number" so the caller can fall through
    to the next one; a zero or a negative is a real number and stays clamped.
    """
    try:
        return max(minimum, min(int(value), maximum))
    except NUMBER_ERRORS:
        return None


def load_config():
    """Load config.json, handling env var, AppData, dev, and bundled EXE paths."""
    # Priority 0: the directory the shell names for mutable files. A packaged
    # install keeps config.json in APPDATA and exports NUKECORD_CONF; without
    # this, a module run by hand fell through to a legacy guess and could read a
    # different fleet than the panel next to it.
    conf_dir = os.environ.get("NUKECORD_CONF") or os.environ.get("NUKECORD_DATA")
    if conf_dir:
        try:
            candidate = os.path.join(conf_dir, "config.json")
            if os.path.exists(candidate):
                with open(candidate, encoding="utf-8") as f:
                    return _as_object(json.load(f))
        except Exception:
            pass

    # Priority 1: Environment variable set by GUI launcher
    env_config_path = os.environ.get("CONFIG_PATH")
    if env_config_path:
        try:
            if os.path.exists(env_config_path):
                with open(env_config_path, encoding="utf-8") as f:
                    return _as_object(json.load(f))
        except Exception:
            pass

    # Priority 2: Bundled config
    if getattr(sys, 'frozen', False):
        bundled_config_path = os.path.join(sys._MEIPASS, "config.json")
        if os.path.exists(bundled_config_path):
            try:
                with open(bundled_config_path, encoding="utf-8") as f:
                    return _as_object(json.load(f))
            except Exception:
                pass

    # User AppData config path
    user_config_dir = os.path.join(os.getenv('LOCALAPPDATA', ''), "NukeBot")
    user_config_path = os.path.join(user_config_dir, "config.json")

    paths_to_try = [
        user_config_path,  # AppData path
        CONFIG_PATH,  # Normal path (next to exe)
        os.path.join(os.getcwd(), "config.json"),  # Current working directory
        os.path.expanduser("~/config.json"),  # Home directory fallback
    ]
    
    for path in paths_to_try:
        if not path:
            continue
        try:
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    config_data = _as_object(json.load(f))
                    return config_data
        except (OSError, ValueError):
            # Unreadable or not JSON: try the next location, exactly as if it
            # were absent. A legacy `config` module that raises is handled by
            # get_token; nothing here needs a bare except.
            continue
    
    return {}


def get_token():
    # PRIORITY 1: Environment variable (set by GUI multi-bot launcher)
    env_token = os.environ.get("BOT_TOKEN") or os.environ.get("NUKE_TOKEN")
    if env_token:
        return env_token.strip()
    
    # PRIORITY 2: Root "token" field in config.json
    cfg = load_config()
    # A hand-edited file can hold a number or an object here. `(12345).strip()`
    # raised AttributeError at import, and this module is imported by every
    # module, so one wrong type in "token" stopped the whole run.
    token = str(cfg.get("token") or "").strip()
    if token:
        return token
    
    # PRIORITY 3: Legacy config.py import
    try:
        from config import TOKEN
        return str(TOKEN or "").strip()
    except Exception:  # noqa: BLE001 - no legacy module, or one that misbehaves
        return ""


TOKEN = get_token()


def get_str(key, default=""):
    val = load_config().get(key, default)
    if val is None:
        return default
    return str(val).strip() or default


def get_int(key, default, minimum=1, maximum=250):
    n = _clamp_int(load_config().get(key, default), minimum, maximum)
    if n is not None:
        return n
    return _clamp_int(default, minimum, maximum) or minimum


def get_list(key, default=None):
    if default is None:
        default = []
    val = load_config().get(key, default)
    return val if isinstance(val, list) else default


def get_server_name(default="Nuked"):
    val = get_str("server_name", "").strip()
    return val[:100] if val else default


def get_channel_name(default="nuked"):
    val = get_str("channel_name", "").strip()
    return val[:100] if val else default


def get_channel_count(default=250):
    return get_int("channel_count", default, 1, 250)


def get_messages_per_channel(default=10):
    """How many lines one channel gets, from the same knob omega reads.

    The standalone nuke/loop modules used to hard-code 10, so a panel preset
    that asked for 3 per channel still got 10 and the budget the operator set
    was silently tripled. Reads ``omega.messages_per_channel`` first, then a
    top-level key, then the default.
    """
    cfg = load_config()
    omega = _as_object(cfg.get("omega"))
    for source in (omega, cfg):
        if "messages_per_channel" in source:
            n = _clamp_int(source["messages_per_channel"], 1, 100)
            if n is not None:
                return n
    return _clamp_int(default, 1, 100) or 1


def keep_branding() -> bool:
    """True when a run must leave the guild's name and icon as they are.

    Every rebrand is a guild PATCH, and that bucket is the one that hands back
    a 20-minute retry_after. An operator who set the branding from the panel
    does not want a nuke renaming the server under it either.
    """
    return bool(load_config().get("keep_branding"))


def get_channel_msg():
    """STRICT - Only GUI messages"""
    cfg = load_config()
    messages = cfg.get("channel_messages", [])
    if isinstance(messages, list) and len(messages) > 0:
        msg = random.choice(messages)
        print(f"[CUSTOM MSG] {msg[:100]}...")
        return msg
    
    print("[CUSTOM MSG] No messages set in GUI - skipping")
    return ""


def load_guild_icon(fallback_filename, user_icon_path=None):
    """Load guild icon, prioritizing config-specified path, then user-provided path, then bundled, then fallback."""
    # Priority 1: Configuration-specified icon path
    cfg = load_config()
    config_icon_path = cfg.get("server_icon_path", "")
    if config_icon_path and os.path.exists(config_icon_path):
        try:
            with open(config_icon_path, "rb") as f:
                return f.read()
        except Exception:
            pass

    # Priority 2: User-provided icon path
    if user_icon_path and os.path.exists(user_icon_path):
        try:
            with open(user_icon_path, "rb") as f:
                return f.read()
        except Exception:
            pass

    # Priority 3: Bundled custom icon (if any)
    base_dir = FUNCTIONS_DIR
    if getattr(sys, 'frozen', False):
        base_dir = os.path.join(sys._MEIPASS, "functions")

    custom_bundled = os.path.join(base_dir, "custom_icon.png")
    if os.path.exists(custom_bundled):
        with open(custom_bundled, "rb") as f:
            return f.read()

    # Priority 4: Bundled fallback icon
    fallback_bundled = os.path.join(base_dir, fallback_filename)
    if os.path.exists(fallback_bundled):
        with open(fallback_bundled, "rb") as f:
            return f.read()
            
    return None


def get_dm_messages(default=None):
    if default is None:
        default = []
    return get_list("dm_messages", default)


def get_webhook_burst(default=30):
    """How many webhook messages one channel gets.

    ``omega.webhook_messages_per_channel`` when the panel set it, otherwise the
    speed preset's ``webhook_burst``. A preset is pacing first; an explicit
    number in the config still wins, so an operator who typed 30 gets 30 on
    every preset.
    """
    cfg = load_config()
    omega = _as_object(cfg.get("omega"))
    for source in (omega, cfg):
        if "webhook_messages_per_channel" in source:
            n = _clamp_int(source["webhook_messages_per_channel"], 1, 200)
            if n is not None:
                return n
    return max(1, min(speed_knob("webhook_burst", default), 200))


def get_webhook_messages(default=None):
    if default is None:
        default = []
    return get_list("webhook_messages", default)

def get_chaos_role_name(default=""):
    return get_str("chaos_role_name", "")

def get_webhook_name(default="nuke-{rand}"):
    return get_str("webhook_name", default)


def get_webhook_avatar(default=""):
    """The webhook avatar, as an https URL.

    Discord takes a URL for a webhook avatar, never a local file, so a path here
    would be silently ignored by the API. The caller logs the skip instead of
    sending something Discord will drop.
    """
    value = get_str("webhook_avatar", default).strip()
    if not value.startswith(("https://", "http://")):
        return ""
    return value[:400]

def load_guild_asset(config_key):
    """Read a guild image from the path named by a config key.

    The icon has its own fallback chain; banner and splash do not, because a
    guild that cannot hold one (boost tier) should simply skip it rather than
    send a bundled stand-in. Returns None when the key is empty or unreadable.
    """
    path = str(load_config().get(config_key) or "").strip()
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def get_server_icon_path_from_env():
    """Retrieves the server icon path from environment variable."""
    return os.environ.get("SERVER_ICON_PATH", "")

def format_webhook_name():
    template = get_webhook_name()
    return template.replace("{rand}", str(random.randint(10000, 99999)))


# Full Speed Presets
#
# One dict per preset, one key per knob, so the panel, the modules and this
# file cannot drift. `speed_knob()` / `speed_float()` are the only readers.
#
# The concurrency keys are the fan-out for each module. `create_concurrency`
# and `create_delay` are separate on purpose: channel creation is the route
# Discord throttles hardest. Measured on the sandbox: 16 concurrent POSTs
# trip a 429 whose retry_after reads ~24h, while the same 10 creates sent
# one at a time 0.5s apart all land. Hence concurrency 1 and a real delay;
# deletes and sends take far more in parallel.
SPEED_PRESETS = {
    "normal": {
        "semaphore": 25,
        "batch_delay": 0.4,
        "guild_spacing": 1.2,
        "delete_delay": 0.0,
        "ban_delay": 0.3,
        "rebrand_delay": 0.5,
        "chunk_size": 10,
        "delay_min": 2.0,
        "delay_max": 6.0,
        "nuke_concurrency": 8,
        "flood_concurrency": 24,
        "purge_concurrency": 8,
        "webhook_concurrency": 12,
        "chaos_concurrency": 8,
        "super_concurrency": 8,
        "super_flood_concurrency": 32,
        "loop_concurrency": 8,
        "guild_concurrency": 2,
        "create_concurrency": 1,
        "create_delay": 1.0,
        "create_backoff": 6.0,
        "cycle_sleep": 4.0,
        "lockdown_sleep": 0.5,
        "webhook_burst": 12,
    },
    "fast": {
        "semaphore": 40,
        "batch_delay": 0.15,
        "guild_spacing": 0.5,
        "delete_delay": 0.0,
        "ban_delay": 0.1,
        "rebrand_delay": 0.2,
        "chunk_size": 25,
        "delay_min": 0.5,
        "delay_max": 2.0,
        "nuke_concurrency": 16,
        "flood_concurrency": 48,
        "purge_concurrency": 16,
        "webhook_concurrency": 24,
        "chaos_concurrency": 16,
        "super_concurrency": 16,
        "super_flood_concurrency": 64,
        "loop_concurrency": 16,
        "guild_concurrency": 4,
        "create_concurrency": 1,
        "create_delay": 0.5,
        "create_backoff": 4.0,
        "cycle_sleep": 1.5,
        "lockdown_sleep": 0.25,
        "webhook_burst": 30,
    },
    "max": {
        "semaphore": 60,
        "batch_delay": 0.0,
        "guild_spacing": 0.0,
        "delete_delay": 0.0,
        "ban_delay": 0.0,
        "rebrand_delay": 0.0,
        "chunk_size": 50,
        "delay_min": 0.0,
        "delay_max": 0.5,
        "nuke_concurrency": 32,
        "flood_concurrency": 64,
        "purge_concurrency": 32,
        "webhook_concurrency": 48,
        "chaos_concurrency": 32,
        "super_concurrency": 40,
        "super_flood_concurrency": 100,
        "loop_concurrency": 32,
        "guild_concurrency": 8,
        "create_concurrency": 1,
        "create_delay": 0.25,
        "create_backoff": 2.5,
        "cycle_sleep": 0.0,
        "lockdown_sleep": 0.05,
        "webhook_burst": 60,
    },
}


def get_speed_preset():
    """Preset named by config ``speed_preset``; unknown values fall back to fast."""
    name = get_str("speed_preset", "fast").lower()
    return SPEED_PRESETS.get(name, SPEED_PRESETS["fast"])


def describe_speed() -> str:
    """One line naming the preset and the knobs a run is about to use.

    Printed by every module at startup so the log proves which preset was live
    instead of asking the operator to trust the panel.
    """
    name = get_str("speed_preset", "fast").lower()
    if name not in SPEED_PRESETS:
        name = "fast"
    preset = SPEED_PRESETS[name]
    return (
        f"speed={name} create={preset['create_concurrency']}@{preset['create_delay']}s "
        f"flood={preset['flood_concurrency']} wipe={preset['nuke_concurrency']} "
        f"cycle={preset['cycle_sleep']}s"
    )


def speed_knob(key: str, default: int) -> int:
    """Integer knob from the active speed preset, floored at 1.

    Modules call this instead of hard-coding a concurrency, so switching the
    preset in the panel actually changes how hard they push. A preset missing
    the key (an older config, a hand-edited file) falls back to ``default``.
    """
    try:
        return max(1, int(get_speed_preset().get(key, default)))
    except NUMBER_ERRORS:
        return max(1, int(default))


def speed_float(key: str, default: float) -> float:
    """Float knob from the active speed preset. Never negative."""
    try:
        return max(0.0, float(get_speed_preset().get(key, default)))
    except NUMBER_ERRORS:
        return max(0.0, float(default))


def get_omega_config():
    """The ``omega`` block from config, normalised to dict."""
    return _as_object(load_config().get("omega"))


async def ban_member(member, reason=" "):
    import discord
    try:
        await member.ban(reason=reason, delete_message_seconds=604800)
    except TypeError:
        await member.ban(reason=reason, delete_message_days=7)


if __name__ == "__main__":
    print("Settings loaded successfully")