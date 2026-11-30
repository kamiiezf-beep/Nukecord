# Nukecord — operator guide

This is the practical guide: install it, wire it to tokens, understand every
field the panel shows, and know what each module does before you press the
button. The architecture — governor, worker pool, omega pipeline internals — is
in `README.md`. This file is the tutorial that sits in front of it.

---

## 1. What Nukecord is

A control surface for a fleet of Discord bot tokens. One Electron window, one
local Python backend, one JSON config. Every button in the UI is an HTTP call to
that backend; every backend action spawns or steers a module process that talks
to Discord over REST and the gateway.

Nothing runs in the browser. Close the window and the backend it spawned stops;
a run already in flight is killed with its process tree.

Three ways to drive it:

| surface | what it is | when to use it |
|---|---|---|
| **Panel** (Electron app) | the window, six views | normal operation |
| **CLI tools** (`tools/*.py`) | fleet, autopilot, verify, sandbox | automation and testing |
| **HTTP API** (`/api/*`) | the same routes the panel uses | scripting, CI, another front end |

---

## 2. Install

### 2.1 Packaged (recommended)

Download `Nukecord-Setup.exe` from the releases page and run it. It is a
per-user install, no admin prompt, and it does not delete your data on uninstall.

On first launch the app creates its home and seeds it:

```
%APPDATA%\Nukecord\
  config.json        live config — this is the file everything reads
  media\             attachment pool (seeded with the shipped files)
  cache\             guild icon cache
  harvest.json       operator (user) tokens
```

The installer ships a **clean seed**: empty tokens, empty bot cards, empty panel
account, no file paths. Your credentials never leave your machine. If you built
the installer yourself from a working checkout, `tools/selftest_seed.py` fails
the build when the seed stops being clean — run it before you publish.

Replace the empty tokens (section 4).

### 2.2 From source

```powershell
git clone https://github.com/kamiiezf-beep/Nukecord
cd Nukecord
python -m pip install discord.py aiohttp        # the only two runtime deps
python web/server/app.py --port 8765             # backend, dev port
```

Then either open `http://127.0.0.1:8765` in a browser, or run the Electron shell
against that backend:

```powershell
cd web/electron
npm install
npm start
```

`npm start` in dev spawns its own backend on a random port, so you do not need
the manual `app.py` unless you want a fixed port for curl or the UI test suite.

### 2.3 Build the installer yourself

```powershell
cd web/electron
npm run dist            # electron-builder --win nsis -> web/dist-web/Nukecord-Setup.exe
```

The frozen Python runtime and the `functions/`, `tools/`, `server/`, `ui/`
directories are bundled as resources. No Python install is required on the
target machine. Every one of those directories is packaged with a filter that
drops `__pycache__` and `*.pyc`, so the installer carries source and the frozen
interpreter — not the bytecode of whoever last ran the suites. The bundled
runtime is Python 3.14; the suites are green on 3.12, 3.13 and 3.14, and
`tools/selftest_package.py` guards the packaging rules.

---

## 3. First run, in order

1. **Settings → Accounts** — paste a *user* token. This is the operator
   session; it is what the panel uses to list your guilds and what grants need.
   Bot tokens cannot list guilds a bot is not in.
2. **Fleet** — paste each *bot* token, one card per bot, press **Re-check
   tokens**. A green card means the token authenticated and the bot's name and
   ID were read back. Red means invalid, or the bot was never invited.
3. **Content** — set the brand (server name, about text, icon), the message
   pools, and drop media in. **Save content**.
4. **Deploy** — pick the server, tick the bots, press **Nuke**. Watch the log
   strip: `msg/s`, pings, and the governor rate are live.
5. **Verify** — read the server back from Discord's side and see what actually
   landed.

If a bot is not in the target server, invite it first:

```
https://discord.com/oauth2/authorize?client_id=<application_id>&scope=bot&permissions=8
```

The `application_id` is on the bot card after validation.

---

## 4. Tokens

Two kinds, and they are not interchangeable.

| kind | what it can do | where it goes |
|---|---|---|
| **bot token** | everything the bot has permissions for: channels, roles, messages, bans, webhooks | Fleet view, one per card |
| **user token** | list *your* guilds, read guild settings, act as you | Settings → Accounts, and `harvest.json` |

Resolution order for a module's token (`settings.get_token`):

1. `BOT_TOKEN` or `NUKE_TOKEN` in the environment — set by the launcher for
   every child process
2. the root `"token"` field in `config.json`
3. a legacy `config.py` with `TOKEN`

`CONFIG_PATH` is authoritative for the config file. A module never guesses
where the config lives; the launcher always passes the path.

Everything else the panel writes lives **in the same directory as the config**:
`supervisor.json`, `runs.json`, `verify.json` and `media/`. Point `CONFIG_PATH`
at another directory and you get a complete separate profile — no spec, no run
history, no supervisor state carried across. `NUKECORD_DATA` moves that whole
directory at once and is what the packaged app uses so state lands in
`%APPDATA%\Nukecord` rather than beside the read-only install.

---

## 5. The config file

`config.json` is the whole state. The panel rewrites it; you can also edit it by
hand while the app is closed. Unknown keys are preserved.

The server heals a short config at startup. If the file is missing or was
replaced by a fragment — deleting it and pressing Save used to write a file
holding nothing but the `panel` block — every top-level key the file lacks is
copied from the shipped seed before the panel boots. **Additive only:** a value
you set is never overwritten, a complete config is not touched, and a second
pass changes nothing. The log says how many keys were filled:

```
[config] filled 20 missing key(s) from the shipped defaults
```

### 5.1 Root keys

| key | type | meaning |
|---|---|---|
| `token` | string | fallback bot token (env wins) |
| `server_name` | string | name a rebrand writes, max 100 |
| `server_description` | string | guild "about" text — needs the `COMMUNITY` feature to store |
| `server_icon_path` | string | path to a png/jpg/gif/webp used as the guild icon |
| `channel_name` | string | channel name template, max 100 |
| `channel_topic` | string | channel topic template, max 1024 |
| `channel_count` | int 1–250 | channels one module builds |
| `keep_branding` | bool | leave the guild's own name and icon alone (section 9) |
| `channel_messages` | list | pool for channel floods |
| `dm_messages` | list | pool for DMs |
| `webhook_messages` | list | pool for webhook floods |
| `webhook_name` | string | webhook username template, default `omega-{rand}` |
| `webhook_avatar` | string | **https URL only** — Discord will not accept a local file |
| `media` | list | attachment refs, https URLs or filenames in `media/` |
| `speed_preset` | `normal` \| `fast` \| `max` | pacing and fan-out (section 7) |
| `modules` | object | legacy GUI on/off flags |
| `bots` | list | token cards: `name`, `token`, `valid`, `assigned_module`, `application_id`, `guilds`, `key` |
| `omega` | object | pipeline budget (section 8) |
| `panel` | object | remembered UI state |

### 5.2 Template placeholders

Every message, channel name and topic supports:

| token | expands to |
|---|---|
| `{i}` | the slot index, 0-based |
| `{n}` | the slot index, 1-based |
| `{rand}` | a random 5-digit number |
| `{date}` | `YYYY-MM-DD` |
| `{time}` | `HH:MM:SS` |

`{rand}` is re-expanded per send. `{i}` is per slot, so two channels flooding
concurrently never share an index.

### 5.3 Panel state

```json
"panel": {
  "account": "<user token>",
  "last_guild": "1574582874718609468",
  "selected": ["b1", "b2"],
  "dry_run": false,
  "nuke_all": false,
  "auto": false,
  "tokens": ["<user token>", "..."]
}
```

Reopening the app lands you where you left off: last server, last bot picks,
last speed preset. **Settings → Forget** clears it.

---

## 6. The panel, view by view

Keyboard: `1`–`7` switch views, `/` focuses the command box, `n` nukes, `v`
verifies.

### 6.1 Deploy

The main event.

- **Server grid** — every guild the operator account can see, with member and
  channel counts. Search filters by name. **Refresh** re-reads the fleet.
- **Bot selection** — tick which validated bots join the run. With none ticked
  the panel falls back to the last selection, then to all validated bots.
- **nuke all servers** — run against every guild instead of the picked one.
- **dry run** — plan the whole run, touch nothing. Use it once before every
  unfamiliar config.
- **Stat strip** — `messages / s`, `bans / s`, `pings sent`, `rate limit`
  (governor rps, live), `phase` (which omega phase is running).
- **Nuke** — launches the fleet. While a run is active the button becomes
  **Stop**, which kills the process tree. A stopped run is recorded as
  **stopped**, not as a failure: the exit code is kept because it happened, and
  the history row says who ended it. No read-back follows a stop — a flood you
  ended on purpose is not a mismatch.
  A run also ends if the panel does: the engine puts every run in a Windows job
  that is killed when the engine closes, and the engine itself exits when the
  window that started it disappears. Task Manager, a crash, a stalled updater —
  nothing is left connected to Discord with nobody watching.
- **Verify** — one read-back of the picked server: channels, roles, topics,
  icon, and how many recent messages carry `@everyone`. The result is stored in
  `/api/state.verify` and survives a reload.
- **Verify all** — same, one server at a time, across the fleet.

A clean single-guild Nuke triggers an automatic read-back when the child exits,
so a green exit code is never the last word. The manual button is the same
check on demand; the automatic one is the claim.

### 6.2 Modules

Every original attack, one card each, under the name it shipped with: **Nuke**,
**Super Nuke**, **Loop**, **Total Purge**, **Silent Ban**, **Chaos Mode**,
**Mass DM**, **Webhook Spam**, **Clean Exit**, **Omega**. Hover a card head or a
field for the full description.

- **Server** — scope the run to one server, or leave it on *every server the
  fleet is in*. The picked id is passed to the launcher as `GUILD_IDS`, so a
  click can never escape the server you picked.
- **Bots** — the chips under the scope bar. All ticked by default; untick one
  and it sits the run out.
- **Fields** — each card shows only the knobs that module reads, with the
  engine's own bounds (`min` / `max` in the input). A value past the ceiling is
  clamped before it reaches the child, never after.
- **Run** — opens the spec (`target`, `bots`, every field), then starts
  `tools/run_module.py`, which spawns one child per bot. Stop still kills the
  whole tree, because the launcher is the single child the control plane owns.
- **dry run** — the switch in the scope bar. While it is on, the note reads
  `dry run`, the spec says *plan only, nothing is sent*, and Run passes
  `--dry-run` to the launcher: it prints the argv it would have started and
  exits without a token being used. Arm it once before an unfamiliar config.
- The note under each card says whether it is `one pass` or `until stopped`;
  Omega adds `phases in Settings`.

### 6.3 Content

Everything a run says, wears, and attaches.

- **Brand** — server name, about text, icon / banner / splash paths.
  **Pull from Discord** fills the fields from the picked server; **Apply now**
  pushes them immediately (this is a live edit, not a saved value).
  Banner and splash need boost tier 2 — on an unboosted guild Discord accepts
  the edit and keeps nothing, so the field reports `unset`.
- **branding during runs** — `rewrite name + icon every run` or `keep the
  server's own name + icon`. This is `keep_branding` (section 9).
- **Message pools** — one message per line. Channel, webhook, and DM pools are
  separate. Counts next to each label are live.
- **webhook name / avatar / attach every** — one identity per webhook (not per
  message); avatar must be an https URL; `attach every N` puts one pooled file
  on every Nth send, `0` is text only.
- **Media** — drag a file onto the drop zone, or paste a URL and **Add URL**
  (reference) / **Grab** (download into `media/`). See section 10.
- **Send test** — sends exactly one message with one pooled file to the picked
  server. The cheapest way to prove the token, the pool and the attachment path
  all work before a real run.
- **Save content** — writes to `config.json`. Nothing here takes effect until
  saved, except **Apply now** and **Send test**, which are immediate by design.

### 6.4 Fleet

One card per bot: avatar, name, application ID, guild count, health dot.

- **Add a bot token** — paste a token, **Add bot** identifies it against
  `/users/@me`, writes it to `config.json` with its application id, and hands
  you the invite URL. Accept that link in the server and the guild appears in
  Deploy on the next hydrate — no operator account needed. A user token is
  refused here with the reason, because every module identifies as a bot.
- **Invite / Check / Remove** on every card — open the invite URL, re-validate
  the token and count its servers, or delete it from `config.json` (with a
  confirm; nothing is sent to Discord, the bot stays in the server).
- **Re-check tokens** — validates every token against `/users/@me` and reads
  back the bot's name, ID and guild list.
- **Speed preset** — four cards, see section 7.

### 6.5 Loop

Nuke → verify → heal → sleep → repeat. The view is titled **Loop**; `autopilot`
stays a working command and the supervisor's own name in the config.

- **Arm / stop** — the big switch. While armed the supervisor keeps the loop
  alive across a crash, a quota wall, or a backend restart.
- **Stats** — cycles completed, last cycle duration, last ping count, how many
  cycles verified clean, seconds until the next cycle, egress mode.
- **Cycle target** — `0` means run until stopped. Any other number stops after
  that many cycles.
- **Crash retries** — how many times the supervisor restarts a crashed cycle
  before it gives up. **20 by default.** `0` means the first crash ends the
  loop. The ladder is 15s, 30s, 60s, 120s, 300s, then 10 minutes for every
  attempt after that, so twenty retries ride out a bad night without hammering
  the API. A clean cycle forgives the whole budget; pressing **Stop** costs
  nothing. **Set retries** changes the budget on a loop that is already armed —
  the next crash uses the new number.
- **Reset counters** — clears the displayed stats, not the run.
- **Pings per cycle** — sparkline of the last cycles.
- **Recent runs** — newest first, persisted to disk, survives a restart. Each
  row carries the exit code, and a run you stopped carries `stopped` instead of
  a red code; open a row to see the argv and the ending. A row the panel never
  finished writing is stamped `interrupted` on the next start, not left saying
  `running`.

Each cycle: `nuke_fleet.py` against the selected guilds, parse every
`[OMEGA] <phase>: {...}` report, `verify.py` with a separate bot, and if the
guild does not match the config, a heal pass (rebrand + purge + create + flood)
and a second verify. Threads are skipped by default — every cycle purges them at
the top, so creating them buys nothing.

### 6.6 Log

Live stream of everything the engine prints.

- **Filter** — substring match, case-insensitive. `filter <text>` in the command
  box does the same thing.
- **auto-scroll** — follow the tail. Turn it off to read while a run writes.
- **Export** — download every line this session printed.
- **Clear** — clears the view, not the file on disk.

### 6.7 Settings

- **Accounts** — operator user tokens. Add, switch, remove. The account chip in
  the top bar is the same list.
- **Pipeline budget** — `channels`, `messages / channel`, `channel concurrency`.
  Applies to the next run. Values are clamped to the range the engine actually
  runs (1–500, 1–100, 1–40) and the inputs adopt the clamped echo.
- **Server settings** — verification level, explicit content filter, default
  notifications, AFK timeout, locale. **Read from Discord** fills them,
  **Apply settings** pushes them and grades each field by read-back.
- **Remembered state** — what is persisted, the config path, and **Forget**.

### 6.8 Command box

Top bar, `›`. Typing opens a dropdown under the box: every command and every
module, with its description on the right. `Up`/`Down` moves, `Tab` completes
the name, `Enter` runs the highlighted row, `Escape` closes it. Typing `purge`
finds **Total Purge**; typing a module name opens its card and its spec.

Known words run immediately:

```
nuke  verify  auto  autopilot  stop  refresh  log  deploy  modules  content
media  fleet  settings  clear  export  filter <text>
```

Anything else is treated as a rough idea: the backend rewrites it into a real
spec (`/api/spec`), the panel shows the spec in a confirm modal, and only then
does it run. Nothing executes from free text without you seeing the plan.

---

## 7. Speed presets

Four cards, three engine presets. The cards set the *budget* (channels ×
messages); the engine preset sets the *pacing and fan-out*.

| card | channels | messages | engine preset | note |
|---|---|---|---|---|
| `safe` | 60 | 3 | `normal` | gentle. survives a cold bucket, no penalties. |
| `fast` | 120 | 6 | `fast` | the working default. ~40 msg/s per bot. |
| `extreme` | 250 | 10 | `max` | full budget. expect some 429s, governor absorbs them. |
| `push` | 400 | 20 | `max` | past the sane line. fastest, throttled hardest. |

The engine presets (`functions/settings.py`, `SPEED_PRESETS`) each carry 23
knobs. Every module reads them through `speed_knob()` / `speed_float()`, and
logs the preset it is actually using at startup:

```
[NUKE] speed=fast create=1@0.5s flood=48 wipe=16 cycle=1.5s
```

| knob | normal | fast | max | what it paces |
|---|---|---|---|---|
| `semaphore` | 25 | 40 | 60 | fleet-wide request slots |
| `batch_delay` | 0.4 | 0.15 | 0.0 | pause between batches |
| `guild_spacing` | 1.2 | 0.5 | 0.0 | pause between guilds |
| `delete_delay` | 0.0 | 0.0 | 0.0 | pause between deletes |
| `ban_delay` | 0.3 | 0.1 | 0.0 | pause between bans |
| `rebrand_delay` | 0.5 | 0.2 | 0.0 | pause between brand edits |
| `chunk_size` | 10 | 25 | 50 | member-chunk size |
| `delay_min` / `delay_max` | 2.0 / 6.0 | 0.5 / 2.0 | 0.0 / 0.5 | jitter window |
| `nuke_concurrency` | 8 | 16 | 32 | channels wiped at once |
| `flood_concurrency` | 24 | 48 | 64 | channels written at once |
| `purge_concurrency` | 8 | 16 | 32 | purge workers |
| `webhook_concurrency` | 12 | 24 | 48 | webhook workers |
| `chaos_concurrency` | 8 | 16 | 32 | role grants at once |
| `super_concurrency` | 8 | 16 | 40 | super-nuke create workers |
| `super_flood_concurrency` | 32 | 64 | 100 | super-nuke flood workers |
| `loop_concurrency` | 8 | 16 | 32 | loop wipe workers |
| `guild_concurrency` | 2 | 4 | 8 | guilds in parallel |
| `create_concurrency` | 1 | 1 | 1 | channel creates in parallel — **always 1**, see below |
| `create_delay` | 1.0 | 0.5 | 0.25 | seconds between creates |
| `create_backoff` | 6.0 | 4.0 | 2.5 | pause after a refused create |
| `cycle_sleep` | 4.0 | 1.5 | 0.0 | seconds between loop cycles |
| `lockdown_sleep` | 0.5 | 0.25 | 0.05 | seconds between lockdown ticks |
| `webhook_burst` | 12 | 30 | 60 | messages per webhook |

### Why creation is the one slow thing

Channel creation is the route Discord throttles hardest, and the published
numbers are wrong in both directions.

**A mass delete poisons the create route for a few seconds.** Wipe then create
immediately: one channel, then `retry_after: 86400`. Wipe, wait eight seconds,
create: sixty creates, zero refusals. Nuke and Super Nuke settle for
`create_settle` seconds (default 8) between the delete pass and the create pass.

**The advertised reset is the window length, not the drain time.** A live create
after a wipe answers:

```
x-ratelimit-limit: 2000
x-ratelimit-remaining: 1550
x-ratelimit-reset-after: 80279.861
```

1550 tokens still in the bucket. discord.py reads that 22-hour window and
refuses the next call from its own cache, without sending it. Nukecord caps the
advertised window while tokens remain, so the client keeps asking; a bucket that
really is empty still reports `remaining: 0` and still waits out its reset.

**A long refusal is probed, not obeyed.** When a call comes back with a wait past
`RATELIMIT_WAIT` (60 s), the process opens one shared ten-second window for that
label. Every worker that lands inside it waits it out and retries with the first
one. Two windows per label, then the block counts as real and the phase stops
rather than spending its remaining budget on known refusals. That shared window
is the difference between 250 channels and one.

Measured after all three fixes: **250 of 250 channels, zero failures, 160 s** on
one bot, and **63 s** across a four-bot fleet.

`create_concurrency` stays at 1 on every preset — parallel creates buy nothing
and cost the bucket. The dial that matters is `create_delay`.

An explicit number in the config always beats the preset: if you type
`omega.webhook_messages_per_channel: 30`, you get 30 on every preset. The preset
is pacing; your number is the budget.

---

## 8. Modules

Each module is a standalone process. The launcher passes `BOT_TOKEN`,
`CONFIG_PATH`, `GUILD_IDS`, `BOT_INDEX` and `BOT_COUNT`; the module imports
`core` and `settings` and runs its own gateway client.

The panel does not spawn modules directly. **Modules** posts to `/api/module`,
which starts `tools/run_module.py` — one child, one process per bot, `[b1]`
prefixed output relayed into the log. That keeps the control plane's
one-child-per-run rule and its tree-kill, while every bot still gets its own
token and its own index. The same launcher runs from a terminal:

```powershell
python tools\run_module.py --module super_nuke --bots b1,b2 --guild 123456789
python tools\run_module.py --module loop --set cycles=1 --dry-run
```

| module | file | what it does | key knobs |
|---|---|---|---|
| `omega` | `functions/omega.py` | the full pipeline, 12 phases | `omega.*` |
| `nuke` | `functions/nuke.py` | wipe, rebuild, flood | `channel_count`, `messages_per_channel` |
| `super_nuke` | `functions/super_nuke.py` | multi-bot channel saturation | `SN_*` env, `BOT_COUNT` |
| `purge` | `functions/purge.py` | wipe, rebrand, ban wave, lockdown | `LOCKDOWN_CYCLES` |
| `silent` | `functions/silent.py` | mass ban, no channel noise | — |
| `dm` | `functions/dm.py` | mass DM with embed rotation | `dm_messages` |
| `webhook` | `functions/webhook.py` | webhook create / spam / delete | `webhook_burst` |
| `chaos` | `functions/chaos.py` | all-permissions role injection | `chaos_concurrency` |
| `loop` | `functions/loop.py` | endless wipe / rebuild / flood | `LOOP_CYCLES` |
| `clean` | `functions/clean.py` | leave every guild | — |

`LOOP_CYCLES` and `LOCKDOWN_CYCLES` are environment bounds for testing: unset
means forever, `1` means one pass then a clean exit. That is how the endless
modules are testable at all.

### 8.1 Omega

The pipeline, in order. Every phase is independently fatal — one failing phase
does not abort the rest.

| phase | action | gate |
|---|---|---|
| `rebrand` | name, icon, description, verification off, filter off, all-message notifications | `keep_branding` skips name + icon |
| `invites` | delete every active invite | — |
| `roles` | delete roles under the bot's top role, optionally create admin roles | — |
| `emoji` | delete every emoji and sticker | — |
| `purge` | delete every channel and thread | — |
| `create` | top up to `omega.channels` — only the missing count | — |
| `flood` | `messages_per_channel` per channel, with mentions | — |
| `webhooks` | create webhook(s), burst, delete | — |
| `threads` | `thread_budget` public threads fleet-wide, sequential | — |
| `ban` | ban every non-admin member | `ban_members` |
| `god` | create an all-permissions role, grant to survivors | `god_role` |
| `dm` | DM every non-bot member | `mass_dm` |

Omega config block:

```json
"omega": {
  "channels": 250,
  "channel_concurrency": 16,
  "flood_concurrency": 64,
  "messages_per_channel": 10,
  "webhook_messages_per_channel": 30,
  "webhooks": 5,
  "threads_per_channel": 3,
  "thread_budget": 24,
  "roles_to_create": 0,
  "attach_every": 0,
  "phases": ["rebrand", "invites", "roles", "emoji", "purge", "create",
             "flood", "webhooks", "threads", "ban", "god", "dm"],
  "ban_members": true,
  "mass_dm": false,
  "god_role": false,
  "autonuke": true,
  "leave_after": false
}
```

Notes that matter in practice:

- `webhooks` is a **fleet total**, not per channel. Discord allows roughly two
  webhook creations per guild per ten minutes. The phase creates that many
  across the whole fleet and spends the budget on messages.
- `thread_budget` is fleet-wide for the same reason: thread creation is a
  guild-level bucket with minute-long 429s.
- `create` **tops up**. It counts writable channels and creates only the
  missing ones. With an index-based name (`nuke-{i}`) the name *is* the slot, so
  repeated runs are idempotent. With `{rand}` there is no identity to match, so
  it falls back to counting and may overshoot slightly; the next purge trims it.
- `autonuke` keeps the guild locked after the pipeline: new channels are deleted
  and new members banned. `leave_after` makes each guild a one-shot.
- `OMEGA_ONESHOT=1` makes a child drain and exit even when `autonuke` is set.
  This is what gives the launcher an exit code.

A fleet run shards the owned phases by `BOT_INDEX` / `BOT_COUNT`, so five bots
create a 250-channel budget once instead of 1250. The flood phase stays
broadcast: every token has its own per-channel bucket, so five bots put five
times the messages in every channel.

### 8.2 Super Nuke

N bots in one guild, each with a slice of the channel budget.

- `SN_CHANNELS` — total channel budget, default 250
- `SN_SECONDS` — burst length; `0` floods until stopped
- `SN_CONCURRENCY` — create/clear workers
- `SN_FLOOD_CONCURRENCY` — channels written at once
- `BOT_MESSAGES` — pool, `||` separated

Order is deliberate: snapshot, clear, settle, claim, flood. Clear and claim are
serialised because a previous run's `snuke-XXX` channels are still present while
the deletes are in flight — counting them as "already made" and then deleting
them leaves the guild empty. The settle (`create_settle`, default 8 s) is what
keeps the create route open: a mass delete followed immediately by creates
answers `429 retry_after: 86400` after the first one. Measured live, 250/250
channels with zero failures.

### 8.3 Nuke / Loop

`nuke` wipes, rebuilds `channel_count` channels, and floods each with
`messages_per_channel` lines. `loop` does the same thing forever, one cycle per
`cycle_sleep`, and keeps a single required channel so the guild never goes
empty.

Both call `core.refresh_channels()` before wiping. The gateway channel cache
goes stale the moment another module deletes something; without the refresh a
pass spends its attempts on 404s and floods into ghosts.

### 8.4 Purge / Silent

`purge` wipes channels, rebrands, bans non-admins, then keeps ticking on
`lockdown_sleep` until `LOCKDOWN_CYCLES` (or forever). `silent` is the ban wave
without channel noise.

Both skip channels Discord refuses to delete on a community guild — the rules
channel and the public-updates channel answer `50074` instead of going away.
`core.undeletable_channel_ids()` names them up front so the pass does not burn a
request and a retry on each.

### 8.5 DM / Webhook / Chaos

`dm` messages every non-bot member with the DM pool, rotating embeds. It cannot
message a user who shares no guild with the bot — Discord answers
`50278 Cannot send messages to this user due to having no mutual guilds`. That
is a Discord rule, not a bug; the module reports `0 sent, 1 failed` and moves on.

`webhook` creates one webhook per channel with **one identity** (a single
username, not a new random name per message), bursts `webhook_burst` messages
with optional avatar and pooled files, then deletes the hook.

`chaos` creates an all-permissions role and grants it. It reuses the role if it
already exists instead of creating duplicates.

---

## 9. `keep_branding`

`"keep_branding": true` means a run must leave the guild's own name and icon
alone. Every rebrand path honours it: `nuke`, `purge`, `loop`, and omega's
`phase_rebrand`. The log says so:

```
[NUKE] branding kept — keep_branding is on
```

Everything else still happens — channels are wiped and rebuilt, messages flood,
roles change. Only the identity is held. Use it when you want the attack without
the defacement, or when the icon is one you cannot put back.

Panel equivalent: **Content → branding during runs → keep the server's own name
+ icon**.

---

## 10. Media pool

Attachments come from one pool, shared by channel floods, webhook floods,
threads, and the preview button.

A media ref is either:

- an **https URL**, or
- a **filename** inside `<config dir>/media/`

Limits, enforced at load:

| limit | value |
|---|---|
| per file | 8 MiB |
| refs | 25 |
| total pool | 64 MiB |

Files dropped into `media/` are picked up even if they are not listed in
`config.json` — the directory is the second source. Names listed in the config
are tried first.

**Magic bytes win over extensions.** A file named `240.png` that is actually a
JPEG is renamed on load and sent as `240.jpg`:

```
[MEDIA] 240.png: bytes are jpg, sending as 240.jpg
```

This matters because Discord renders by content type, and a mislabelled
attachment shows as a broken image. A URL that 404s or exceeds the size cap is
logged and skipped; one bad ref never stops the run.

`attach_every` decides how often a file rides along: `0` is text only, `1` is
every message, `N` is one in every N. It is per module — channel floods, webhook
bursts and threads each read it.

---

## 11. Verify

Two modes, one difference: **manual verify looks, automatic verify claims.**

| mode | trigger | what it asserts |
|---|---|---|
| manual | **Verify** / **Verify all** / `POST /api/verify` | what Discord reports right now |
| automatic | a single-guild Nuke child exiting 0 | that the run did what it said |

Both read from Discord's side: guild name, icon hash, description, channel
count, channel topics, role count, and a sample of the most recent messages
counting how many carry `mention_everyone`. A run that exits 0 but left no
ping-flagged messages is a failed run — that is the case this catches.

`POST /api/verify` returns **409** while another verification is in flight, so
two readers cannot race each other into a wrong answer. The last result lives in
`/api/state.verify` and survives a reload.

From the CLI:

```powershell
python tools/verify.py --guild 1574582874718609468 --expect-channels 250 --json
```

---

## 12. HTTP API

The backend binds `127.0.0.1` only. Every route is JSON in, JSON out.

| method | route | purpose |
|---|---|---|
| GET | `/api/health` | `{ok, pid, version}` — liveness only |
| GET | `/api/state` | the whole panel state |
| GET | `/api/stream` | server-sent events: log lines and state deltas |
| POST | `/api/panel` | remembered UI state (last guild, picks, toggles) |
| POST | `/api/tokens` | add / switch / remove an operator account |
| POST | `/api/settings` | pipeline budget + `speed_preset` |
| GET | `/api/settings/guild` | read a guild's switches |
| POST | `/api/settings/guild` | apply switches, grade by read-back |
| GET | `/api/media` | list the pool |
| POST | `/api/media` | upload a file — raw body, name in `?name=` |
| DELETE | `/api/media` | remove a ref |
| GET | `/api/media/raw` | serve one pooled file |
| POST | `/api/media/fetch` | download a URL into `media/` |
| POST | `/api/preview` | send one message with one pooled file |
| POST | `/api/content` | save pools, media refs, and `brand` as a nested object |
| GET | `/api/brand` | read the picked guild's brand |
| POST | `/api/brand` | apply brand now, graded |
| POST | `/api/nuke` | launch a fleet run |
| GET | `/api/modules` | the module catalogue, the roster, and every reachable server |
| POST | `/api/module` | run one module — `{module, bots, guild \| all: true, values, dry_run}` |
| POST | `/api/bots` | `add` / `remove` / `probe` / `invite` a bot token |
| POST | `/api/autopilot` | arm / disarm the loop |
| POST | `/api/supervisor` | cycle target, crash retries, reset counters |
| POST | `/api/spec` | turn free text into a run spec |
| POST | `/api/verify` | one read-back (409 if busy) |
| POST | `/api/verify_all` | every guild, sequentially |
| POST | `/api/stop` | kill the running process tree |
| GET | `/api/log` | the session log |
| GET | `/api/log/export` | the log as a download |
| GET | `/api/metrics` | request counters, latency, governor state |

Status codes are honest about Discord's answers: a Discord `400`, `403` or
`429` is mirrored, everything else becomes `502`. A route that says it applied
something has read it back first.

`/api/state` top-level keys:

```
ok, panel, accounts, bots, guilds, config_path, omega, content,
hydrated_at, run, metrics, supervisor, verify, runs
```

Example — read the state and check the effective preset:

```powershell
$s = Invoke-RestMethod http://127.0.0.1:8765/api/state
$s.omega.speed_preset
$s.verify
```

---

## 13. Discord's own limits

Measured on a real guild, not guessed. These are the reasons the engine looks
the way it does.

| limit | observed behaviour | how Nukecord handles it |
|---|---|---|
| global | 50 req/s per token | governor sits at 48, `NUKE_RPS` overrides |
| channel create | 429 with `retry_after` ≈ 86 000 s, route really open in < 1 s | `create_settle` after a wipe, shared probe window, `create_delay` |
| channel delete | generous, parallel; a thread whose parent is deleted answers 404 | `nuke_concurrency` / `purge_concurrency`, and `call(gone_ok=True)` counts the 404 as done |
| per-channel send | 5 messages / 5 s per token | `flood_concurrency` spreads across channels |
| webhook create | ~2 per guild per 10 min | `omega.webhooks` is a fleet budget |
| thread create | guild bucket, minute-long 429s | `thread_budget`, sequential, abort after 3 misses |
| guild PATCH | tight bucket | `rebrand_delay` |
| community channels | rules + public-updates refuse deletion (`50074`) | skipped and named in the log |
| DM | no mutual guild → `50278` | reported as a failed target, not retried |
| guild "about" | only stores with the `COMMUNITY` feature | reported `skipped`, not counted as a failure |
| banner / splash | need boost tier 2 | reported `unset` |
| default notifications | absent from some guild read-backs | graded `not reported` |

The pattern behind all of it: **a 429 whose `retry_after` is measured in hours
is a wall, not a delay — and often not even that.** Two things are true at once
and both matter:

- **The advertised number is fiction on channel create.** The route answers
  `429 retry_after: 86400` and then serves a create 0.3 s later. Obeying it
  literally throws away work that would have landed.
- **The client believes it before the server says anything.** discord.py caches
  the window and refuses the call locally, so the process looks blocked when no
  packet has left it.

So a wait past `RATELIMIT_WAIT` (60 s) is probed: one shared ten-second window
per label, two windows maximum, then the call is abandoned and the phase stops.
`report_giveups` prints how many calls were lost so a run never claims `complete`
after quietly dropping half its work.

---

## 14. Sandbox workflow

Before you point this at a server you care about, snapshot it.

```powershell
python tools/sandbox.py snapshot --guild <id> --config NukeBotConfig\config.json
```

Writes `NukeBotConfig\sandbox_<id>.json`:

- guild identity: name, description, icon hash **and the icon bytes**
- every channel: id, name, type, position, topic, parent, nsfw flag
- every role: id, name, colour, permissions, position, hoist, mentionable
- every emoji: id, name, animated flag

Restore:

```powershell
python tools/sandbox.py restore --guild <id> --config NukeBotConfig\config.json
```

Diff:

```powershell
python tools/sandbox.py diff --guild <id> --config NukeBotConfig\config.json
# match
```

Two things worth knowing:

1. **The icon is stored as bytes, not just a hash.** Discord drops an icon asset
   the moment the guild is re-iconed — the old hash 404s on the CDN forever. A
   snapshot that stored only the hash could not put the picture back. This was
   learned the hard way; see section 17.
2. **Restore cannot resurrect a deleted channel's message history.** It rebuilds
   structure and identity. Messages are gone. Snapshot before a destructive run,
   not after.

Restore is not automatic. It runs only when you call it.

---

## 15. Test suites

All Python suites are offline: no sockets, no tokens, fake requests.

```powershell
python tools/selftest_all.py          # every suite, one line each
```

| suite | covers |
|---|---|
| `deploy_selftest.py` | panel + fleet argv construction |
| `selftest_api.py` | every write route, speed-preset contract |
| `selftest_autopilot.py` | loop policy, frozen clock |
| `selftest_brand.py` | brand pull/apply grading, create phase stop |
| `selftest_chaos.py` | god-role grant: humans only, cache fallback, role reuse |
| `selftest_core.py` | governor, `bounded_map`, `call` retries, bucket cache, probe window |
| `selftest_media.py` | pool limits, magic-byte sniffing |
| `selftest_modules.py` | the module catalogue and the launcher |
| `selftest_panel.py` | panel prune, BOM tolerance |
| `selftest_seed.py` | the installer seed never carries operator credentials |
| `selftest_supervisor.py` | supervisor state machine |

The UI suite needs a browser with CDP:

```powershell
node tools/uitest/run.cjs             # drives the real UI in Brave on :9333
```

`tools/uitest/mock.cjs` serves `web/ui` plus a recorded `/api/state` and answers
every route `app.js` calls, so the UI is driven end to end without an engine, a
token, or a child process. Real input goes through CDP — what the test clicks is
what a hand clicks.

Three smaller tools sit beside it, all pointed at whatever is listening on
`:9333`:

```powershell
node tools/uitest/audit.cjs           # every control, and whether anything listens
node tools/uitest/console-watch.cjs   # reload, then print every exception
node tools/uitest/probe.cjs 9333 "document.title"
node tools/uitest/eval-cmd.cjs 9333 "@expr.js"
```

`audit.cjs` is the one that pays for itself: a button with no click listener
anywhere on its path is a control the operator can press and nothing happens, and
no ordinary test notices — every check drives a control that works. Two of those
shipped before the audit existed. The UI suite now fails on a dead button.

Live tests, against the sandbox guild only:

```powershell
python tools/livetest.py --mode staged     # 89 requests, cleans up after itself
python tools/module_sweep.py nuke          # one module, full report
python tools/module_sweep.py               # every module, in order
python tools/live_range.py state           # the disposable range guild
python tools/live_range.py run super_nuke --bots b1,b2,b3,b4 --set channels=250
```

`livetest.py` refuses any guild other than the locked sandbox id. `module_sweep`
takes a before/after snapshot and prints what changed, so a module that silently
did nothing is visible.

`live_range.py` drives the disposable range guild through the same
`tools/run_module.py` the panel uses, and carries the raw probes that separated
a real rate limit from a client-side one: `serial` (one create at a time),
`burst` (parallel creates), `reopen` (poll until the route serves again), `wall`
(measure where creates stop landing).

---

## 16. Troubleshooting

| symptom | cause | fix |
|---|---|---|
| `no BOT_TOKEN in environment` | module launched without a token | launch from the panel, or set `BOT_TOKEN` + `CONFIG_PATH` |
| every call 401s in a script | `rest.Client` defaults to user-token headers | pass `is_bot=True` |
| `403` reading a single message | user tokens are refused on that route | list the channel and match by id |
| `429 ... retry in 86000s` | channel-create bucket, usually right after a mass wipe | expected; `create_settle` waits it out and the shared probe retries. If it persists past two probes the bucket really is closed |
| `N call(s) abandoned` in the log | a bucket stayed closed through both probes | wait a minute and re-run; the phase stops instead of burning its budget |
| guild icon 404s after a re-icon | Discord dropped the asset | restore from a snapshot that stored `icon_b64` |
| `0 sent, N failed` on DM | no mutual guild | expected; not retryable |
| `no targets` on silent/ban | every non-bot member is admin | expected — a bot cannot ban above itself |
| `no human members` on chaos | the guild holds only bots | expected; the god role goes to humans only |
| `not in <id> — nothing to do` | that bot is not in the picked server | expected; the scope line names it instead of closing in silence |
| channels vanish but no flood | flood phase found no sendable channel | check `messages_per_channel` and the pool |
| webhook avatar rejected | local path instead of https URL | use an https URL |
| `banner: unset` / `splash: unset` | guild has no boost tier 2 | expected |
| `description: skipped` | guild lacks the `COMMUNITY` feature | expected |
| preset change did nothing | explicit config number wins | remove `omega.webhook_messages_per_channel` etc. |
| `pool is at its 64 MiB cap` | too many refs | trim `media` |
| backend won't start | port taken | `--port 0` for a random port, or pick another |
| panel shows old state after a crash | state is hydrated from disk | **Refresh** in the command box |

---

## 17. Known losses and hard limits

Recorded plainly so nobody re-discovers them:

- **Guild icons are not recoverable after a re-icon unless you stored the
  bytes.** The sandbox guild's original icon (`8fc0ac8e…`) is gone: Discord
  404s every extension and size, and the deploy cache entry is a 490-byte error
  page. `sandbox.py` now stores `icon_b64` for exactly this reason.
- **A 250-channel rebuild in one run is possible now.** It was not, for three
  reasons that all lived in the client rather than the server; see §7. Measured
  after the fix: 250/250 in 160 s on one bot, 63 s across four.
- **Message history does not come back.** Restore rebuilds structure, not
  content.
- **Community guilds always keep two channels.** The rules and public-updates
  channels cannot be deleted, by anyone.
- **`premium_tier 0` means no banner, no splash, no vanity URL.** No amount of
  permissions changes that.

---

## 18. File map

```
gui.py                     legacy Tkinter builder (still works)
web/server/app.py          HTTP backend, all routes
web/server/supervisor.py   autopilot process supervision
web/ui/                    panel: index.html, app.js, styles.css
web/electron/main.js       Electron shell, spawns the backend
functions/core.py          governor, bounded_map, call, snapshots, refresh
functions/settings.py      config + token resolution, speed presets
functions/omega.py         the 12-phase pipeline
functions/super_nuke.py    multi-bot saturation
functions/nuke.py          wipe / rebuild / flood
functions/purge.py         wipe / rebrand / ban / lockdown
functions/silent.py        ban wave, no noise
functions/dm.py            mass DM
functions/webhook.py       webhook flood
functions/chaos.py         role injection
functions/loop.py          endless cycle
functions/clean.py         leave every guild
functions/media.py         attachment pool, byte sniffing
tools/sandbox.py           snapshot / restore / diff
tools/livetest.py          staged live bench
tools/live_range.py        disposable range guild: run, wall, burst, serial, reopen
tools/module_sweep.py      per-module live sweep
tools/verify.py            read-back verifier
tools/autopilot.py         autonomous loop
tools/nuke_fleet.py        per-phase fleet runner
tools/strip_admin.py       drop a bot's admin so Silent Ban has a target
tools/unban.py             lift a ban so a bot can be re-invited
tools/small_omega_config.py clone the config with a small Omega budget
tools/selftest_*.py        offline suites
tools/uitest/              CDP-driven UI suite
```

---

## 19. Shortcuts

| key | action |
|---|---|
| `1`–`6` | switch view |
| `/` | focus the command box |
| `n` | nuke |
| `v` | verify |
| `Ctrl+S` | save (legacy GUI) |
| `Ctrl+O` | open config (legacy GUI) |
| `F5` | launch all (legacy GUI) |

Command box words: `nuke`, `verify`, `auto`, `autopilot`, `stop`, `refresh`,
`log`, `deploy`, `content`, `media`, `fleet`, `settings`, `clear`, `export`,
`filter <text>`.

---

## 20. Publishing a release

The installer is not in the repo — it is 100 MB and gitignored. It is built
locally and attached to a GitHub Release.

```powershell
# 1. prove the tree before you ship it
python tools/selftest_all.py                     # 11/11, includes selftest_seed
node tools/uitest/run.cjs                        # 261 checks, needs Brave on :9333

# 2. build the installer from the current checkout
cd web/electron
npm run dist                                     # -> web/dist-web/Nukecord-Setup.exe
```

If the build dies with `EBUSY: resource busy or locked ... Nukecord.exe`, Windows
Defender is scanning the freshly written 188 MB binary. Nothing is holding it —
wait a few seconds, delete `web/dist-web` and run `npm run dist` again. A stale
`Nukecord.exe` from a previous test launch does the same thing; close it first.

If it dies with `Cannot create symbolic link : A required privilege is not held`
while extracting `winCodeSign`, that is `signAndEditExecutable: true` pulling
electron-builder's signing toolkit. Its archive holds macOS `.dylib` symlinks
that Windows refuses to create without Developer Mode, the extraction counts as
failed, and electron-builder re-downloads into a **new hash directory** on every
attempt — so pre-extracting the cache does not fix it either.

The flag exists to do two jobs: sign, and rewrite the exe's version resource.
There is no cert, so signing is dead weight, and turning the flag off also turns
off the rewrite — which is why the installed app reported "GitHub, Inc. /
Electron 33.4.11" in Task Manager. `web/electron/stamp-exe.cjs` does the rewrite
on its own through `rcedit`, wired in as `build.afterPack`, so it runs after the
app directory is packed and before NSIS builds the installer:

```json
"afterPack": "stamp-exe.cjs"
```

It finds `rcedit-x64.exe` in the electron-builder cache and sets `CompanyName`,
`ProductName`, `FileDescription`, `LegalCopyright`, file/product version and the
icon. If rcedit is missing it warns and leaves the exe unstamped rather than
failing the build. `signAndEditExecutable` stays `false`.

```powershell
# 3. prove the packaged app seeds clean, not your config
python -c "import json;d=json.load(open(r'web/dist-web/win-unpacked/resources/seed/config.json',encoding='utf-8'));print('LEAK' if d.get('token') or d.get('bots') else 'CLEAN')"
```

**The seed rule.** `web/electron/seed/` is the only config the installer ships.
It holds no tokens, no bot cards, no panel account and no file paths. It used to
be `NukeBotConfig/config.json`, which meant every download carried the
developer's live tokens — `tools/selftest_seed.py` now fails the suite if the
build points back at the live config or the seed regains a credential.

Then publish. `gh` is not required — `tools/release.ps1` talks to the REST API
directly and takes the same token `tools/push.ps1` uses:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/release.ps1 `
  -Tag v2.0.0 `
  -Title "Nukecord 2.0.0" `
  -NotesFile tools/release-notes/v2.0.0.md
```

It creates the release, or patches it if the tag already exists, deletes the old
asset and uploads the new one, then checks the uploaded byte count against the
file on disk. Re-running it on the same tag is safe, so a rebuild does not need a
new version number. Write the notes as a markdown file under
`tools/release-notes/` — passing a long multi-line string on the command line
mangles the request body and GitHub answers 404.

The release goes to `kamiiezf-beep/Nukecord` (the writable fork), not upstream.

The installer is unsigned, so Windows SmartScreen shows "Unknown publisher" on
first run — **More info → Run anyway**. Signing needs a code-signing certificate;
`signAndEditExecutable` is off in `web/electron/package.json` until there is one.

Uninstalling does **not** delete `%APPDATA%\Nukecord` — config, media and run
history stay put, so a reinstall picks up where you left off.
