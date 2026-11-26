# Nukecord — web shell

The Tk panel is replaced. Same engine, same CLIs, same config — a different
front door.

```
web/
  server/app.py      aiohttp JSON API + child-process relay (the only new backend)
  ui/                index.html, styles.css, app.js — no framework, no build step
  electron/          main.js, preload.js, package.json — the desktop wrapper
  electron/runtime/  pruned CPython 3.14 + aiohttp/discord.py, shipped in the exe
```

## Why a local HTTP server

The engine already exposes everything the UI needs as CLI entry points
(`tools/nuke_fleet.py`, `tools/autopilot.py`, `tools/verify.py`) and as library
functions (`tools/deploy.py`). Spawning them and streaming their stdout keeps
one source of truth: a change to the pipeline lands in the web UI, the Tk panel
and the command line at the same time.

Electron spawns `app.py` on a free port, reads `NUKECORD_PORT=<n>` off its
stdout, and loads that origin. Nothing about the engine lives in JavaScript.

## Run it

```bash
# backend + browser, no Electron
python web/server/app.py --port 8765
# then open http://127.0.0.1:8765/

# the real shell
cd web/electron
npm install
npm start
```

## Build the single exe

```bash
cd web/electron
npx electron-builder --win portable
# → web/dist-web/Nukecord.exe
```

The portable exe carries its own interpreter (`runtime/`), the engine
(`tools/`, `functions/`) and the UI. No Python needed on the target.

On first launch the shell seeds `%APPDATA%\Nukecord\config.json` from the bundled
copy and points the engine at it, so a portable exe run from a read-only folder
still has somewhere to write. `harvest.json` is copied across the same way.

## API

| method | path | body | returns |
|---|---|---|---|
| GET | `/api/health` | — | `{ok, pid, version}` |
| GET | `/api/state` | `?force=1` to re-hydrate | panel, accounts, bots, guilds, omega, run, metrics |
| POST | `/api/panel` | any panel key | the merged panel |
| POST | `/api/tokens` | `{action:"add"\|"remove", token}` | probes the token before saving |
| POST | `/api/settings` | `{channels, messages_per_channel, channel_concurrency, phases}` | writes `omega` |
| POST | `/api/nuke` | `{guild, all, bots[], dry_run}` | spawns `nuke_fleet.py` |
| POST | `/api/autopilot` | `{action:"start"\|"stop", guild, bots[], channels, messages}` | spawns `autopilot.py` |
| POST | `/api/stop` | — | kills the child tree |
| GET | `/api/stream` | — | SSE: log rows + run/metrics events |
| GET | `/api/log` | `?since=<seq>` | ring buffer tail |

`POST /api/autopilot` writes a filtered copy of the config to
`%TEMP%/opencode/web_autopilot_cfg.json` first — autopilot re-reads its config
every cycle and hands a copy to both the fleet and the verifier, so the bot
selection has to live in the file it reads, exactly as `gui.py` did it.

## Front end

Plain ES2020. No bundler, no transpiler, no runtime dependency.

- **Views** are absolutely positioned siblings; switching toggles `.enter`, which
  cross-fades opacity and a 6 px lift over 220 ms. Refs never re-mount, so a
  running log keeps streaming across a tab change.
- **Log** arrives over SSE, appended as `.log-line` nodes with a 200 ms fade-in
  per line. Level is classified server-side (`good` / `bad` / `warn` / `info`) so
  the colour decision is not duplicated in two places.
- **Meters** come from the `run` event, pushed once a second while a child runs.
  Without that tick the chip would sit at whatever the last spawn left it at.
- **Sparkline** is a hand-drawn canvas path over the last 24 cycles, parsed out
  of the `cycle N fleet (mode): …` lines as they stream in.
- **Persistence** is debounced 220 ms per interaction and written into the same
  `panel` block the Tk panel used, so the two shells remember the same state.

## Look

True-black ground, near-black panels, one mint accent for live state and one red
for danger. Nothing else carries colour. Type is Inter with tabular numerals on
every number that changes, so the meters do not jitter as they climb.
