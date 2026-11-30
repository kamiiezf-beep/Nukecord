# Nukecord

[![release](https://img.shields.io/github/v/release/kamiiezf-beep/Nukecord?label=download)](https://github.com/kamiiezf-beep/Nukecord/releases/latest)
[![suites](https://github.com/kamiiezf-beep/Nukecord/actions/workflows/suites.yml/badge.svg)](https://github.com/kamiiezf-beep/Nukecord/actions/workflows/suites.yml)

Multi-bot Discord attack console. An Electron window drives a local Python
backend, which spawns one isolated process per bot token — each with its own
token, config path and working directory — and steers them through the modules
below. A Tkinter builder (`gui.py`) still ships and still works.

**Install:** grab `Nukecord-Setup.exe` from
[Releases](https://github.com/kamiiezf-beep/Nukecord/releases/latest) and run it.
SmartScreen says "Unknown publisher" because the installer is not signed —
**More info → Run anyway**. First launch seeds `%APPDATA%\Nukecord` with an
empty config; nothing is pre-filled.

**New here? Read [`GUIDE.md`](GUIDE.md).** It covers install, tokens, every
config key, every panel view, every module, the media pool, the HTTP API and
Discord's measured limits. This file is the architecture behind it.
[`CHANGELOG.md`](CHANGELOG.md) is what changed and when.

Two sections do most of the work:

- **[§6.2 Modules](GUIDE.md#62-modules)** — every attack as a card under its
  original name (Nuke, Super Nuke, Loop, Total Purge, Silent Ban, Chaos Mode,
  Mass DM, Webhook Spam, Clean Exit, Omega), with the server and bot scope bar.
- **[§6.4 Fleet](GUIDE.md#64-fleet)** — paste a bot token, get the invite URL,
  accept it in a server. No operator account needed.

## Quickstart

```powershell
# packaged: download Nukecord-Setup.exe from Releases and run it
# from source:
git clone https://github.com/kamiiezf-beep/Nukecord
cd Nukecord
python -m pip install discord.py aiohttp
python web/server/app.py --port 8765          # backend
cd web/electron && npm install && npm start   # window
```

Then: Settings → paste an operator user token, Fleet → paste bot tokens and
press **Re-check tokens**, Content → set brand and message pools, Deploy → pick
the server and press **Nuke**.

## Layout

```
web/electron/main.js    Electron shell, spawns the backend, seeds %APPDATA%
web/server/app.py       HTTP backend, every /api/* route
web/server/supervisor.py autopilot process supervision
web/ui/                 the panel: index.html, app.js, styles.css
web/electron/seed/      the config an installer ships (no credentials, ever)
gui.py                  legacy Tkinter config builder + process launcher
functions/core.py       shared async runtime (governor, bounded_map, call)
functions/omega.py      full-spectrum takeover pipeline
functions/super_nuke.py multi-bot channel saturation
functions/nuke.py       rebuild + flood
functions/purge.py      wipe + rebrand + ban wave + lockdown
functions/silent.py     mass ban, no channel noise
functions/dm.py         mass DM with embed rotation
functions/webhook.py    webhook create/spam/delete flood
functions/chaos.py      all-permissions role injection
functions/loop.py       infinite wipe/rebuild/flood cycle
functions/clean.py      leave every guild
functions/media.py      attachment pool, magic-byte sniffing
functions/settings.py   config + token resolution, speed presets
tools/modules.py        the module catalogue the panel paints and the launcher runs
tools/run_module.py     one module, one child per bot — the panel's launcher
tools/                  sandbox, livetest, module_sweep, verify, selftests
```

## core.py

Every module shares one runtime:

- `GOVERNOR` — adaptive token bucket, default 48 req/s (of Discord's 50 global,
  with headroom for gateway traffic). It bursts a reserve immediately and then
  refills at the sustained rate. A 429 lowers the rate 20% once per window and
  the rate climbs back on a success streak. The hard pause is capped at 45 s:
  Discord hands out `retry_after` values in the hundreds of seconds for
  per-channel buckets, and honouring one literally parks every phase behind a
  single channel operation. Override the ceiling with `NUKE_RPS`.
- `THROUGHPUT` — rolling meter for `req`, `ping` and `fail`, plus the live
  `ping/s` number the consoles print while a flood is running.
- `bounded_map(func, items, concurrency=…)` — queue-fed worker pool. Never
  materialises one coroutine per item, so a 90k-member guild does not allocate
  90k live tasks. Returns `(ok, failed)`.
- `call(func, attempts=5)` — `func` is a zero-arg factory, so retries always
  build a fresh coroutine (the old code re-awaited the same coroutine and
  raised `RuntimeError` on a 429). 429s feed the governor; 5xx and network
  errors back off exponentially; Forbidden/NotFound are terminal and quiet.
- `all_members(guild)` — gateway chunking, falls back to cache.
- `channel_snapshot(guild)` — channels plus active threads, de-duplicated.
- `sendable_text_channels(guild)` — text channels the bot can post in.

## Omega

`omega.py` runs a phase pipeline per guild:

| phase | action |
|---|---|
| rebrand | name, icon, description ("about"), verification off, content filter off, all-message notifications |
| invites | delete every active invite |
| roles | delete every role under the bot's top role, optionally create admin roles |
| emoji | delete every emoji and sticker |
| purge | delete every channel and thread |
| create | top up to `omega.channels` text channels — only the missing count is created |
| flood | `omega.messages_per_channel` messages per channel with mentions |
| webhooks | create webhook, burst `omega.webhook_messages_per_channel`, delete |
| threads | `omega.thread_budget` public threads across the fleet, sequentially |
| ban | ban every non-admin member |
| god | create an all-permissions role and grant it to every survivor |
| dm | DM every non-bot member with the DM pool |

After the pipeline, autocleanup keeps the guild locked: new channels are
deleted and new members banned while `omega.autonuke` is true. Guilds joined
later re-run the whole pipeline.

A fleet run (`tools/nuke_fleet.py`, or the Deploy tab's NUKE button) starts one
process per bot and shards the owned phases — purge, create, webhook and thread
— by `BOT_INDEX`/`BOT_COUNT`, so five bots create a 250-channel budget once
instead of 1250 channels. The flood phase stays broadcast: every token has its
own per-channel bucket, so five bots put five times the messages in every
channel. `OMEGA_ONESHOT=1` makes a child drain and exit even when `autonuke` is
set, which is what gives the launcher an exit code.

### omega config block

```json
"omega": {
  "channels": 250,
  "channel_concurrency": 16,
  "flood_concurrency": 64,
  "messages_per_channel": 10,
  "webhook_messages_per_channel": 30,
  "threads_per_channel": 3,
  "thread_budget": 24,
  "roles_to_create": 0,
  "phases": ["rebrand", "invites", "roles", "emoji", "purge", "create",
             "flood", "webhooks", "threads", "ban", "god", "dm"],
  "ban_members": true,
  "mass_dm": false,
  "god_role": false,
  "autonuke": true,
  "leave_after": false
}
```

`ban_members`, `mass_dm`, `god_role` gate their phases; `autonuke` gates the
join/create handlers; `leave_after` makes each guild a one-shot.
`flood_concurrency` is the throughput dial — the per-channel bucket is 5
messages per 5 s per token, so throughput scales with how many channels are in
flight at once, up to the bot's 50 req/s global.

`webhooks` is a **fleet total**, not per channel: Discord allows roughly two
webhook creations per guild per ten minutes, so the phase creates that many
across the whole fleet and spends the budget on messages
(`webhook_messages_per_channel`) instead. `thread_budget` is the same idea for
threads — thread creation is a guild-level bucket with minute-long 429s, so the
phase creates a small fleet-wide number sequentially and stops after three
consecutive misses rather than sitting in retry for an hour.

`create` **tops up**: it counts the writable channels that exist and creates only
the missing ones. When the name template is index-based (`nuke-{i}`, the
default) the name is the slot, so it creates exactly the indices whose names are
gone — repeated runs are idempotent and a partially rate-limited purge cannot
make the guild grow. A `{rand}` template has no identity to match, so it falls
back to counting, which can overshoot slightly when five bots count at once; the
next purge trims it.

Root-config keys used by rebrand and create: `server_name`,
`server_description` (the guild's about text), `server_icon_path`,
`channel_name`, `channel_topic`.

## Message pools

Pools are `channel_messages`, `dm_messages` and `webhook_messages` in the root
config, one message per line in the GUI. Omega can override them with
`omega.channel_messages` etc. Names support `{rand}`, `{i}` and `{n}`.

## Launching

The window's **Modules** view is the front door: pick a server (or *every
server*), tick the bots, set the knobs on the card, press **Run**. That posts to
`/api/module`, which starts `tools/run_module.py` — one child, one process per
bot, `[b1]`-prefixed output in the log. Stop still kills the whole tree, because
the launcher is the single child the control plane tracks. The same launcher
runs from a terminal:

```powershell
python tools\run_module.py --module super_nuke --bots b1,b2 --guild 123456789
python tools\run_module.py --module loop --set cycles=1 --dry-run
```

The legacy Tkinter builder (`gui.py`) keeps its own tabs:

- Multi Bots tab: paste a token, validate, assign a module, press **LAUNCH ALL**.
- Super Nuke tab: pick 5–10 bots in one guild, one ping message per bot, launch.
  Messages are split on `||` for rotation. `BURST LENGTH` turns the endless
  flood into a measured burst that stops itself and reports a ping total.
- Omega tab: tune the pipeline, press **LAUNCH OMEGA** to run it with the first
  validated bot.
- Deploy tab: per-account server list, per-bot presence dots, batch invite, and
  a NUKE button that runs the whole fleet against one guild (or `nuke all`).
  The log strip shows the live aggregate `msg/s` and the running ping total.
  Flip **autopilot** and the same button launches the autonomous loop instead;
  while it runs the button reads **STOP** and kills the process tree.

  **Verify** sits beside NUKE and does one thing: asks Discord what is actually
  in the picked server — channel count, role count, topics, icon — and reports
  the difference under the action note. A clean single-guild NUKE triggers the
  same read-back on its own when the child exits, so a green run can never be
  the last word. The last read-back is part of `/api/state`, and
  `POST /api/verify {"guild": "...", "expect_channels": 250}` runs one on
  demand (409 while another is in flight).

Measurement tools:

```
python tools/ratebench.py --fleet --channels 48 --messages 10
python tools/sn_bench.py --seconds 30 --channels 250
python tools/nuke_fleet.py --bots b1,b2 --guilds <id>   # per-phase fleet run
python tools/autopilot.py --cycles 0 --interval 120 --guilds <id>
python tools/verify.py --guild <id> --expect-channels 250 --json
python tools/selftest_core.py        # offline runtime assertions
python tools/selftest_autopilot.py   # offline loop-policy assertions
python tools/deploy_selftest.py      # panel + fleet argv assertions
python tools/selftest_supervisor.py  # supervisor state machine, frozen clock
python tools/selftest_panel.py       # panel prune + BOM tolerance
python tools/selftest_api.py         # every write route, fake requests, no sockets
python tools/selftest_all.py         # all of the above, one line each
python tools/gui_smoke.py --nuke cfg.json
python tools/gui_smoke.py --auto cfg.json
```

The web UI has its own suite, and it needs a browser:

```
python tools/uitest/capture.py       # re-capture the fixture from a live server
node tools/uitest/run.cjs            # drive the real UI in Brave on :9333
```

`tools/uitest/mock.cjs` serves `web/ui` plus a recorded `/api/state` and answers
every route `app.js` calls, so the UI can be driven end to end without an
engine, a token, or a child process. Real input goes through CDP, so what the
test clicks is what a hand clicks. It opens its own tab and leaves it on screen.

### Autopilot

`tools/autopilot.py` is the autonomous loop, and the Deploy tab's **autopilot**
switch arms it: NUKE then launches the loop instead of one fleet run, and the
button turns into **STOP** so the tree can be killed from the panel.

One cycle:

1. `nuke_fleet.py` against the selected guild(s) with the panel's bot selection
2. parse every `[OMEGA] <phase>: {...}` report and the ping totals out of the
   children's output
3. `verify.py` — a separate bot reads the guild back from Discord's side
4. if the guild does not match the config (`--expect-channels`, `--expect-name`,
   `--expect-description`, `--expect-icon`, `--expect-topics`), run a heal pass
   (rebrand + purge + create + flood) and verify again
5. append the cycle to a JSONL report (`%TEMP%\opencode\autopilot.jsonl`) and
   print one summary line

`--cycles 0` runs until interrupted; Ctrl+C finishes the cycle in progress,
writes the report and exits 0 if every cycle verified. The panel passes
`NUKECORD_AUTOPILOT_CYCLES` / `NUKECORD_AUTOPILOT_INTERVAL` through when they
are set, which is how the smoke test bounds the loop to a single cycle.

The loop skips thread creation (`--threads 0`): every cycle purges threads at
the top, so spending the guild's 289-second thread bucket on them buys nothing
and stretches a 40-second cycle into minutes. Pass `--threads N` for a cycle
that actually wants them.

Steady state (`--steady`, on by default) separates the two expensive phases.
`purge` — the slowest bucket in the API — runs only on a full pass: the first
cycle, every `--full-every N` cycles (default 10), or with `--no-steady`.
`create` runs whenever the guild is under budget, because topping up by name is
cheap and is exactly what a shortfall needs. Everything else — rebrand, flood,
roles — runs every cycle.

Measured on the five-bot sandbox fleet (250-channel budget, 10 messages per
channel):

| run | pings | wall | best per bot | failures |
|---|---|---|---|---|
| full 12-phase fleet | 12,672 | 5/5 clean | 47.1 msg/s | 0 |
| super-nuke benchmark | 6,584 | 44.4 s | 43.8 msg/s | 0 |
| autopilot cycle | 4,345 | 52 s | 41.4 msg/s | 0 |
| autopilot cycle, 1 bot, 10 channels | 20 | 13 s | 6.8 msg/s | 0 |
| autopilot steady cycle, 5 bots, 100 channels | 500 | 10 s | 59.5 msg/s | 0 |

Aggregate is ~235 msg/s for the fleet — the ceiling is Discord's 50 req/s per
bot global, not the governor, which sits at 48 to leave gateway headroom.

`tools/verify.py` reads rather than trusts: guild name, icon, description,
channel count, topics, role count and a sample of the most recent messages,
counting how many carry `mention_everyone`. A run that exits 0 but left no
ping-flagged messages is a failed run; this is what catches it.

Known limits, all Discord-side and all measured rather than guessed:

- The guild "about" text only stores when the guild has the `COMMUNITY`
  feature. Without it Discord accepts the edit and keeps nothing, so rebrand
  reports `description: "skipped"` and verify does not count it as a failure.
- Webhook creation is ~2 per guild per 10 minutes; the fleet spends one budget
  (`omega.webhooks`) instead of one per channel.
- Thread creation is a guild-level bucket with minute-long 429s; the fleet
  creates `omega.thread_budget` sequentially and aborts after three misses.
- Per-bot ceiling is Discord's 50 req/s global; the governor sits at 48 and the
  observed maximum is ~47 msg/s per token, ~235 msg/s across five.

Shortcuts: `Ctrl+S` save, `Ctrl+O` open config, `F5` launch all.

Each child process receives `BOT_TOKEN`, `CONFIG_PATH`, `ACTIVE_FUNCTIONS_DIR`
and (frozen builds) `PYI_MEIPASS`. `CONFIG_PATH` is authoritative — the module
does not guess where the user's config lives.

## Environment

| var | meaning |
|---|---|
| `BOT_TOKEN` / `NUKE_TOKEN` | token override, highest priority |
| `CONFIG_PATH` | active config file |
| `ACTIVE_FUNCTIONS_DIR` | module directory |
| `SERVER_ICON_PATH` | guild icon for rebrand |
| `NUKE_RPS` | global request ceiling per bot, default 48 |
| `OMEGA_ONESHOT` | drain and exit after the pipeline, even with `autonuke` |
| `BOT_INDEX` / `BOT_COUNT` | fleet shard index and total (owned phases) |
| `BOT_MESSAGES` | super-nuke pool, `||` separated |
| `SN_CHANNELS` | super-nuke total channel budget, default 250 |
| `SN_SECONDS` | super-nuke burst length; 0 floods until stopped |
| `SN_CONCURRENCY` | super-nuke create/clear concurrency |
| `SN_FLOOD_CONCURRENCY` | channels written at once during the super-nuke flood |
| `NUKECORD_AUTOPILOT_CYCLES` | panel autopilot cycle budget, default 0 (forever) |
| `NUKECORD_AUTOPILOT_INTERVAL` | panel autopilot seconds between cycles, default 120 |

## Build

```
pyinstaller Nuked.spec
```

`functions` ships as a data directory; child processes import `core` and
`settings` from the extracted directory on `sys.path`.
