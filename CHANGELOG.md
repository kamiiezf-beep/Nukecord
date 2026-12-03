# Changelog

Everything that shipped, newest first. Versions are the GitHub release tags.

---

## 2.3.72 - 2026-12-03

### Fixed

- **A bot entry with `"token": 5` turned every fleet route into a 500.**
  `config.json` is hand-editable, and `(bot.get("token") or "").strip()` on a
  number is `AttributeError: 'int' object has no attribute 'strip'`. That line
  ran in three places on the `/api/bots` path — the duplicate-token check on
  paste, the removal filter, the application-id backfill — so one malformed
  entry left the fleet page empty. `token_of()` applies the coercion
  `deploy.bot_roster()` already used, at all three sites.
- **One guild with `approximate_member_count: "many"` blanked the whole panel.**
  `_guild_rows()` sorts with `(-row["members"], row["name"].lower())`, and both
  halves read a Discord response body raw. A string count is `TypeError: bad
  operand type for unary -`; an integer `name` is `AttributeError: 'int' object
  has no attribute 'lower'`. Either is a 500 on `/api/state`, the request the
  panel makes on every refresh. `guild_row_members()` and `guild_row_name()`
  coerce at the boundary and the sort key is stringified as a last guard.
- **`modules.get()` raised on a non-string key.** `(key or "").strip()` throws
  on `5` and on `[1, 2]`, so any caller passing a raw request-body value got a
  traceback instead of `None`. Now `str(key or "")` first.

---

## 2.3.71 - 2026-12-02

### Fixed

- **A nuke or a module marked `dry_run: "false"` ran live.** Both handlers tested
  `if body.get("dry_run")`, and `bool("false")` is `True`. The panel sends real
  booleans, so this only fired on a malformed caller — but the reading is the
  worst one in the product: a request that said dry ran deletes. `dry_run` now
  goes through `_flag()`, and anything that is not a literal `true`/`false` is a
  **400** (`dry_run must be true or false`) before any child process exists.
  Applies to `POST /api/nuke` and `POST /api/module`.
- **The loop's progress bar divided by a cycle nobody ran.** `progress()` built
  `per_cycle = bots × channels × messages`, which is the ping count for the guild
  shape only. A DM flood or a webhook cycle lands a completely different number,
  so while a cycle was mid-flight the bar advanced against a product that did not
  describe it. Once a cycle has reported its pings, that measurement wins; with
  no measurement the product is still the fallback.

### Changed

- **Panel: emoji-named servers lost their initial.** `guild.name[0]` and
  `bot.name[0]` take the first UTF-16 unit, which is half a surrogate pair on a
  name like `🎮 Arena` and paints as `�`. A shared `initial()` walks code points.
- **Panel: the image `src` attributes are escaped.** Guild icon id/hash and the
  bot avatar URL come out of a JSON body and were interpolated into
  `<img src="…">` raw. `esc()` on all three, matching every other Discord-sourced
  field on the page.

---

## 2.3.70 - 2026-12-02

### Fixed

- **A 429 `retry_after` could blank the panel or crash the brand routes.** Both
  guild-PATCH handlers in `web/server/app.py` read the wait with
  `float(json.loads(text).get("retry_after") or 0)`:
  - `{"retry_after": 1e400}` parses to `inf`, and the route answered with
    `"retry_after": Infinity`. That is valid Python JSON and invalid JSON to the
    browser, so `res.json()` rejected the **whole** response — the same
    panel-blanking failure 2.3.69 removed from `/api/state`, still reachable from
    a tight image bucket.
  - A string wait was a `ValueError` at the settings site, whose catch listed
    `ValueError` — but the body being a JSON **array** was an `AttributeError`
    at both sites, uncaught.
  Both now go through one `_retry_wait()`: parse, require an object, coerce,
  finite, `0 … 3600`. An infinite wait reads as the ceiling rather than `0s`,
  because the bucket does reopen.
- **`tools/brand.py` read the same field raw.** `float(body.get("retry_after")
  or 0)` raised `ValueError` out of the CLI on a string wait, and a proxy that
  answered with a non-object body had no `.get` at all. `retry_wait()` returns
  `0.0` for every unusable shape, and response bodies are coerced to an object
  at the source (`_object()`), so the refused/`gated` branches cannot
  `AttributeError` on a list either.
- **Arming with a malformed proxy pool was a 500 — or a silently wrong pool.**
  `spec_from()` did `[str(p) for p in body.get("egress") or []]`:
  - `"egress": 5` → `TypeError: 'int' object is not iterable` → 500 on
    `/api/supervisor`.
  - `"egress": {"host": 1}` → armed a pool of `["host"]`, silently discarding
    the value.
  - `[true]`, `["  "]`, `[["http://x"]]` all became junk entries.
  `clean_egress()` refuses a non-list with a 400 that names the field, and
  requires every entry to be a non-empty string or number (a bool is not an
  address).

### Suite

`selftest_api.py` gains 23 checks: seven hostile 429 bodies through
`_retry_wait` plus the finite ceiling, `brand.retry_wait` agreeing on junk,
infinity, a short wait and a list body, `_object` on a non-object body, and the
five malformed egress shapes refused as 400 (with the supervisor left
disarmed), a real pool surviving and no pool reading as an empty pool.

15/15 suites green on Python 3.12 and 3.14.

---

## 2.3.69 - 2026-12-02

### Fixed

- **A damaged `supervisor.json` could take the whole panel down.** `_load()`
  type-checked the top-level scalars and trusted the containers. `spec`,
  `history`, `last_cycle`, `live_cycle` and `egress` survived whatever was inside
  them, and every reader did `int(...)`/`float(...)` on that raw value:
  - `{"spec": {"channels": "lots"}}` → `ValueError` inside `progress()`.
  - `{"spec": {"messages": [1]}}` or a dict `bot_count` → `TypeError`.
  - `{"spec": {"retries": 1e400}}` → `int(inf)` is `OverflowError`; so was an
    `inf` ping count in `live_cycle`, and `clamp_retries()` only caught two of
    the three number errors.
  - `{"next_at": 1e400}`, a NaN `backoff_s`, a NaN `armed_at`, a NaN retry
    budget — all passed the top-level check, then serialised as
    `Infinity`/`NaN`. That is not JSON, so the browser's `res.json()` rejected
    the **entire** `/api/state` payload: one bad float blanked every meter.
  - A `history` row that was not an object broke `_eta()`; a string
    `spec.interval` broke `note_exit()` — the one moment the supervisor most
    needs to keep its head.

  The file is repaired on load now: `_spec_shape()`, `_rows()`, `_mapping()`
  and `_cycle_shape()` coerce the containers, and every reader goes through
  `_count()` / `_seconds()` — finite or the documented default, never an
  exception, never `Infinity` in the payload.
- **A BOM on `supervisor.json` silently disarmed the loop.** Notepad's "UTF-8"
  writes one, the plain `utf-8` read raised, and `_load()` returned the blank
  state: counters, cycle target and spec all zero, as if the run had never been
  armed. Read as `utf-8-sig`, like `runs.json` already was.
- **A palette row could paint a blank description.** The command box takes its
  descriptions from `COMMANDS` and from each module's `summary`; a stale payload
  with no summary rendered an empty column, which reads as a dead control.
  `paletteEntries()` now falls back to a fixed line, and the suite asserts every
  catalogue entry carries a summary.

### Suite

`selftest_supervisor.py` gains 18 checks: fifteen damaged state files (each one
run through `snapshot`, `decide`, `remaining`, `progress` and `note_exit`, with
the payload parsed strictly so `Infinity` fails), a BOM'd file, and
`clamp_retries` refusing infinity while honouring a numeric string.
`selftest_panel.py` gains 4: the command table parses, no row is blank, the
fallback exists, every module has a summary.

15/15 suites green on Python 3.12 and 3.14.

---

## 2.3.68 - 2026-12-02

### Fixed

- **The retry wait was read with a bare `float()` in both 429 handlers.**
  `core._retry_after()` guarded the `Retry-After` header and then computed the
  fallback — `float(exc.retry_after)` — outside that guard. `call()`'s
  `discord.RateLimited` branch did the same with no guard at all. Both values
  come straight out of response JSON, so `{"retry_after": "later"}` raised
  `ValueError` from the one line whose job is to back off, and took the request
  with it.
  - `_retry_after()` now owns both sources and both are guarded: junk reads as
    two seconds, a numeric string is honoured, and infinity is capped at 300 s.
  - The gateway `RateLimited` branch uses the same helper, so the two paths
    cannot drift again.

### Suite

`selftest_core.py` gains 5 checks: a NaN penalty window floors instead of
poisoning the bucket, a junk `retry_after` backs off instead of raising, an
infinite one is capped, a numeric string is honoured, and the gateway
`RateLimited` path reads the same value the same way.

15/15 suites green on Python 3.12 and 3.14.

---

## 2.3.67 - 2026-12-02

### Fixed

- **A rate-limit window is now a finite, bounded number.** `tools/rest.py` read
  the 429 window with `float(body.get("retry_after", 1.0))` and stored header
  windows with `float(reset_after)`. Both fed `asyncio.sleep` unchecked:
  - `retry_after: 1e400` is valid JSON and parses to `inf` — the retry loop set
    the bucket's window to infinity, and every later request on that route
    slept unbounded, which reads as a hung run.
  - `NaN` raised `ValueError` out of `asyncio.sleep` and killed the request.
  - `X-RateLimit-Reset-After: inf` from a proxy did the same to the bucket.
  - All three now go through `_window_seconds()`: junk or non-finite reads as
    the documented default, a negative window floors at zero, and nothing sits
    past `RATE_WINDOW_MAX` (180 s). The top-of-loop bucket wait is clamped to
    the same ceiling, so one bad header can stall a route for at most one
    window instead of the rest of the run.
- **A 429 with no JSON body retried on a one-second guess.** A proxy or captive
  portal answers 429 with an HTML page; the body parse failed and the wait fell
  to `1.0` even when `Retry-After` was right there in the header. The header is
  consulted now, the body is preferred when both exist, and the one-second
  default is the last resort.
- **`"global": "false"` read as a global 429.** `bool(body.get("global"))` is
  the string trap again: a stringified body cut the fleet's rate to 80% and
  started a recover timer for a window that was never global. Only a literal
  `true` shrinks the rate.

### Suite

New `tools/selftest_rest.py` (25 checks, no network — a fake session stands in
for aiohttp): the window helper's eight edges, a hostile header, the clock
proving a quoted window is actually waited, the `Retry-After` fallback on an
HTML 429, the one-second default, infinity not hanging the run, and the string
`global` flag not shrinking the rate.

15/15 suites green on Python 3.12 and 3.14.

---

## 2.3.66 - 2026-12-02

### Fixed

- **Deleting a pooled file another program had open was a 500.** `DELETE
  /api/media` called `path.unlink()` bare. On Windows a file held by the preview
  player, an editor or a scanner mid-scan cannot be unlinked, and
  `PermissionError` is an `OSError` — the handler returned a 500 and a traceback
  in the log for a condition the operator caused and can fix. It is a `409` with
  the file's name and the system's own reason now; a file that vanished between
  the `is_file()` check and the unlink is a `404`, not a crash.
- **A failed write left a `.part` file behind.** Uploads and URL grabs write
  `<name>.part` and rename it over the target, so a reader never sees half a
  file. When the rename failed — target open, disk full, folder read-only — the
  temp file stayed in the media folder: invisible to `media_files()` (it does not
  match the extension whitelist), counted by nothing, cleaned up by nothing.
  - All three write paths now go through `store_media_file()`, which unlinks the
    temp on any failure and returns the reason instead of raising.
  - The "media folder" error on a failed `mkdir` names the folder instead of
    echoing a raw `OSError`.

### Suite

`selftest_api.py` gains 6 checks: a locked file answers 409 and names the file,
it is still on disk, it deletes once the handle closes, a refused rename is a 500
with a reason, no `.part` survives it, and nothing half-written is listed.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.65 - 2026-12-02

### Fixed

- **An infinite knob stopped Omega at import.** `1e400` is valid JSON and
  `json.loads` turns it into `inf`; `int(inf)` raises `OverflowError`, not
  `ValueError`. `omega._int()` caught only `TypeError`/`ValueError`, so a
  hand-edited `{"omega": {"channels": 1e400}}` killed the whole module before
  it started — the same class as the `settings` fix, one layer down.
  `media.attach_every()` had the same hole.
  - Both now catch `core.NUMBER_ERRORS` (which includes `OverflowError`), so a
    knob that is not a usable number reads as its documented default and the
    run continues. Omega's fallback is clamped into range, not returned raw.
- **A retry field holding only spaces was sent as zero.** `Number("   ")` is 0
  and the guard compared against the empty string, so an accidental space in
  the budget field silently meant "never retry". The field is trimmed before
  the refusal now; the panel UI suite covers it beside the empty-field case.

### Suite

`selftest_brand.py` gains 3 checks: infinity reads as off in `attach_every`,
Omega's integer knob falls back for `inf` and for a word, and the module still
imports afterwards. `selftest_panel.py` gains 1 static check for the trim;
`tools/uitest/run.cjs` gains the whitespace-field case (284 checks).

14/14 Python suites green on 3.12 and 3.14, panel UI suite green locally and in
CI.

---

## 2.3.64 - 2026-12-02

### Fixed

- **A flag that said `false` was read as true.** Five request fields were
  coerced with `bool(body.get(...))`, and `bool("false")` is `True`. A client
  that sent a string flag — a hand-written script, a form, a fetch with a
  stringified boolean — got the opposite of what it asked for:
  - `POST /api/preview {"attach": "false"}` attached the pooled file,
  - `POST /api/verify {"expect_icon": "false"}` failed a guild for a missing
    icon it was told not to grade,
  - `POST /api/supervisor {"spec": {"expect_icon": "false"}}` armed the same
    check into every cycle,
  - `POST /api/content {"keep_branding": "false"}` turned branding preservation
    **on**, so the next run overwrote the guild's own name and icon.
  - The four routes now share `_flag()`: a boolean is the flag, a missing key is
    the documented default, and anything else is `400 <field> must be true or
    false` — the rule `/api/nuke` and the supervisor's `all` already used.
  - `spec_from()` claims an expectation only for a literal `True`, so a future
    caller cannot reintroduce the truthy-string reading below the route guard.

### Suite

`selftest_api.py` gains 8 checks: each string flag is a 400 that names the
field, the read-back starts nothing, the supervisor arms nothing, and the
content file keeps its real value.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.63 - 2026-12-02

### Fixed

- **A hand-run module could read a different fleet than the panel.**
  `functions/settings.load_config()` honoured `CONFIG_PATH` and then guessed at
  a legacy `%LOCALAPPDATA%\NukeBot\config.json`, `./config.json` and
  `~/config.json` — but not `NUKECORD_CONF` / `NUKECORD_DATA`, the variables the
  shell exports to name its mutable directory. A packaged install keeps the live
  config in `%APPDATA%\Nukecord`; run `python functions/nuke.py` there without
  `CONFIG_PATH` and it could pick up a stale config from another location while
  the panel beside it listed four bots. The named directory is now read first,
  the same order `media.py` uses, and the legacy guesses remain as fallbacks.
- **Four harness tools still guessed the config path by hand.** `live_range.py`
  indexed `os.environ["APPDATA"]` at import (a `KeyError` on a profile without
  it) and pointed the launcher at that file; `strip_admin.py`, `unban.py` and
  `small_omega_config.py` built `Path.home()/AppData/Roaming/Nukecord` by hand.
  All four go through `paths.conf_dir()`, so they read a checkout, a
  `NUKECORD_CONF` install and a redirected profile the same way the app does.
  `live_range.load()` also refuses a missing, unreadable or non-object config by
  path and reason instead of raising a traceback at the first `.get`.

### Suite

`selftest_invite.py` gains 2 checks: no shipped tool spells the AppData config
path itself, and the four harnesses share the one rule. `selftest_brand.py`
gains 3: `NUKECORD_CONF` wins over `CONFIG_PATH`, a directory without a config
falls back, and the temp fleet is read again afterwards.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.62 - 2026-12-02

### Fixed

- **The retry budget field fought the operator.** The panel repaints the
  supervisor fields from server state every second (and again on every log
  line). `renderAuto()` skipped the write only while the input was *focused*,
  so a value that had been edited but not yet submitted — an empty field being
  cleared to type a new number, a field filled by a screen reader or a test —
  was restored to the old number within a second. The click that followed then
  sent the restored value: an empty field became "set retries to 3" instead of
  a refusal, and the operator never saw the refusal toast.
  - Both supervisor fields now carry a dirty mark, set on `input` and cleared
    only when the server has answered the submission. A repaint cannot touch an
    unsubmitted edit; an empty retry field stays empty and is refused by name.
  - Found by the panel UI suite (`an empty retry field is refused, not sent as
    zero`), which is why 2.3.61's CI panel job was red while the Python suites
    were green.

### Suite

`selftest_panel.py` gains 3 checks: the dirty guard exists on the retry field,
the input listener marks it, and a successful submission clears it.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.61 - 2026-12-02

### Fixed

- **A typo'd bot key in the Modules grid ran the whole fleet.** `POST
  /api/module` with `bots: ["b9"]` logged `dropping unknown bot key(s): b9` and
  then, because the surviving selection was empty and a roster existed, started
  the module with no `--bots` at all — which the launcher reads as *every bot*.
  A stale key left over from a removed token therefore widened the blast radius
  instead of being refused, and the only evidence was a warn line above a run
  that looked intended.
  - A selection that names bots but keeps none is now `400 no matching bot: b9
    not in roster (…)`, the same wording `/api/nuke` already used, and nothing
    is spawned. Omitting `bots` entirely still means the whole fleet — that is
    the launcher's own default, unchanged.
- **`POST /api/tokens {"action": "remove"}` accepted a non-string** in 2.3.59;
  the panel's own Fleet view sends a string, so this was a caller-side hole
  rather than a visible one. Pinned in the suite with the rest of the body-type
  table.

### Suite

`selftest_api.py` gains 3 checks: a selection of only stale keys is refused by
name, and the refusal spawns nothing.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.60 - 2026-12-02

### Fixed

- **The Log view was blank until something new happened.** The panel's log only
  ever grew from the `/api/stream` event source. Open the app five minutes after
  the server started and the Log tab showed an empty box, because nothing had
  ever read the ring the server was already holding — the one place an operator
  looks to find out what went wrong was the one place with no history.
  - `loadLog()` reads `/api/log` and paints the ring on the first look at the
    view (`show()`), and again after `EventSource` reconnects while the local
    buffer is empty. The sequence marker moves to the last row the server sent,
    so the stream resumes from there instead of replaying it.
- **A collapsed governor painted as healthy.** `renderMeters()` read
  `m.rps || 48`, and 0 is Python-falsy on the way out and JS-falsy here: a
  governor reporting `rps 0.0` — fully throttled, nothing going out — showed a
  green `48 rps`. 0 is a reading, not a missing value; the fallback now applies
  only to a non-number, and the severity class follows the real value.

### Suite

`selftest_panel.py` gains 4 checks: the log backfill exists and is hooked to the
first look at the view, and `rps` has no falsy fallback left.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.59 - 2026-12-02

### Fixed

- **`POST /api/brand` with a junk `guild` edited the panel's last server.** The
  helper read `str(body.get("guild") or "")`, and an empty list or dict is falsy
  in Python, so the value read as *absent* and fell through to `last_guild`: a
  typo'd body renamed and re-described a live guild instead of being refused.
  A list also used to reach Discord as the literal id `"[]"`.
  - New `guild_param()`: a guild id is a string or an int, nothing else. A
    non-string on the body is now `400 that server id is not a discord id`;
    `brand_guild_id()` only falls back when the key is genuinely missing.
- **`POST /api/verify_all` with `guild` swept every server.** `guild` is the
  single-server key; the sweep route read it as "no filter" and hydrated the
  whole fleet, spending a 45 s verify child per guild and answering for servers
  nobody asked about. It is now `400 this route sweeps a list — pass guilds:
  [...]`, and the refusal happens before any hydrate.
- **`POST /api/tokens {"action": "remove"}` accepted any type.** A number or an
  object compared unequal to every saved token and answered `200`, so a typo
  looked like a successful removal. It is now `400 token must be a string`, the
  same rule `add` already had.
- **A missing listen address was an `IndexError` during startup.**
  `runner.addresses[0][1]` ran unguarded; an empty list now raises
  `RuntimeError("the api bound no address")` — a sentence in the shell's log
  instead of a traceback the shell cannot classify.

### Suite

`selftest_api.py` gains 9 checks: the guild type table, a junk guild that must
not fall back to the remembered server, the sweep refusal (and that it never
hydrates), and the token-remove type check.

14/14 suites green on Python 3.12 and 3.14.

---

## 2.3.58 - 2026-12-02

### Fixed

- **`tools/invite.py` could not find the config in an installed build.** It was
  the last tool holding `CONF = ROOT / "NukeBotConfig"`, so the copy shipped in
  `resources/tools/` looked beside its own read-only code while the panel had
  already moved the config to APPDATA: "config.json missing" beside a Deploy tab
  listing four bots. Its `invite_<ts>.json` report would also have been written
  into the install directory.
  - Every tool that resolves the config directory now asks one function:
    `tools/paths.py` → `conf_dir()`. `deploy.py`, `fleet.py` and `invite.py`
    each carried their own copy of the rule; thirteen more tools (`wire_bots`,
    `probe_oauth`, `livetest`, `snapshot`, `bench`, `harvest`, `module_sweep`,
    `brand`, `sandbox`, `guild_state`, `run_module`, `nuke_fleet`, `get_media`)
    hard-coded `ROOT / "NukeBotConfig"` and now share it.
  - `tools/selftest_invite.py` scans every shipped tool for the old spelling, so
    a future copy cannot drift back in.
- **The invite dry run demanded a credential it never used.** `--dry-run` is the
  one mode that promises to touch nothing, and `load_operator()` ran before the
  dry-run block: with no harvested session token it exited "run
  tools/harvest.py first" without printing a single line of the plan.
  - The dry run now runs before any operator is loaded and prints
    `operator : not used (dry run)`. A guild *name* is left unresolved and said
    so (`resolved at run time`); only the real grant resolves it.
- **A broken config was a traceback, not a sentence.** A trailing comma
  answered `JSONDecodeError`, a config that is `[]` or `null` failed one line
  later on `cfg.get`, an unreadable file raised `PermissionError`, and a
  `sandbox_lock.json` that was not JSON was the only one already guarded.
  - `load_cfg()` refuses by name with the path it tried, and treats
    `OSError`/`ValueError`/non-object as one sentence.
- **`guilds[].name` was trusted to be a dict in three places.** The name
  resolver indexed `g["name"]`, `confirm()` called `g.get` on every row, and the
  guild read (`GET /guilds/{id}`) called `.get` on whatever body came back, so a
  403 for a guild the operator cannot see was an `AttributeError` three frames
  deep.
  - Every row goes through `_dicts()`; the guild read uses `try_request` and
    falls back to `unknown (operator cannot read this guild)`; channel picking
    filters ids to non-empty strings. The report write is guarded too: a grant
    that already happened is not a failed batch because the file could not be
    written.
- **`functions/media.py` ignored `NUKECORD_CONF`.** `config_dir()` honoured only
  `CONFIG_PATH` and otherwise used the cwd, so media resolved against the
  process's working directory in any path where the shell had set the directory
  and not the file.
- **`module_sweep.first_token()` re-read the config by hand.** A missing file,
  junk JSON or a `bots` row that is a string raised instead of the expected "no
  bot token in the real config"; it now reads through `paths.object_of()` and
  `paths.dicts()`.

---

## 2.3.57 - 2026-12-01

### Fixed

- **`fleet run --guild 123` died on a file the `--guild` made unnecessary.**
  `sandbox_lock.json` was read unconditionally, so a fresh checkout — or any
  install without that file — raised `FileNotFoundError` before the `--guild`
  was looked at. A hand-written `{"guild_id": 123}` then failed further down as
  a number.
  - `sandbox_guild()` reads the lock only when `--guild` is absent, through
    `_object()`, and returns `""` for a missing file, junk JSON or no
    `guild_id`; the run says so and exits 2.
- **Both hand-editable files were parsed as if they were valid.** A trailing
  comma in `config.json` raised `JSONDecodeError`; a `bots` entry that is a
  string, a token saved as a number, or a `validation` that is a string raised
  `AttributeError`. Same family as 2.3.50/2.3.51, in the one tool those patches
  never reached.
  - New `_object()` (UTF-8 BOM read, `OSError`/`ValueError` → `{}`, non-object
    → `{}`), `_dicts()` (object rows only) and `_text()` (any JSON value to a
    stripped string). A broken config is an empty fleet, never a traceback.
- **Two bots with one display name shared one metrics row.** Metrics were keyed
  by display name, so two bots called `Kai` collapsed into one, and the
  per-token table indexed `refs[i]` by dict position — the second bot's request
  count was reported under the first bot's label, off the wrong client.
  - Metrics are now a list in `refs` order, zipped with `refs`; a repeated name
    gets a ` #2` suffix so both rows survive.
- **A dead token raised a traceback** out of `cmd_run` as an `ExceptionGroup`
  before any line could say which token was dead. It is now one sentence and
  exit 2.
- The channel reply is filtered to channel objects with an id before anything
  deletes them.
- **The config was read from the checkout, always.** `CONF = ROOT /
  "NukeBotConfig"` ignored `NUKECORD_CONF`, which a packaged build uses to point
  at APPDATA — so the `fleet.py` inside an install reported an empty fleet while
  the panel beside it showed four bots. `_conf_dir()` now applies
  `deploy._conf_dir()`'s rule: `NUKECORD_CONF`, `NUKECORD_DATA`, a
  `CONFIG_PATH`'s parent, then `NukeBotConfig/`.

### Tests

New suite `tools/selftest_fleet.py` — 38 offline checks covering `_text`,
`_object`, `_dicts`, `discover()` against every malformed shape, `sandbox_guild()`,
`run_fleet()` with duplicate names and a failing worker, and `_conf_dir()` in a
fresh interpreter. The `_conf_dir()` checks compare resolved directories, not
strings — resolving canonicalises case, which is how a temp path spelled in a
different case looked identical and compared unequal on the runner.
`selftest_all.py` picks it up automatically.

**13/13 suites green on 3.12 and 3.14.**

---

## 2.3.56 - 2026-12-01

### Fixed

- **A release could go out on a commit whose suites were red.** `release.ps1`
  checked that the installer exists, that its version resource matches the tag,
  and that it is newer than the packaged payload — all stale-build checks, none
  of them a broken-build check. The release workflow and the suites workflow are
  independent jobs, so the order that really happened was: push, release, CI
  finishes red an hour later on the commit that was already downloadable.
  - The commit's own verdict is now read before anything is created
    (`GET /actions/runs?head_sha=<sha>`). Finished and green → publish.
    Finished and anything else → refuse with the run URL. Still running → wait
    in 10 s steps up to `-CIWaitSeconds` (default 300). Still running at the
    deadline, or no run at all → publish anyway and print the URL, because a
    stuck queue must not hold a build hostage.
  - A lookup that fails (no permission, 404, network) publishes without a
    verdict and says so once. The gate's own plumbing is never a verdict, and
    the gate never prints two contradicting lines.
  - `-SkipCI` for an emergency publish; `-CIGateOnly` runs every check and the
    gate, then stops before creating a release — provable without shipping.

### Tests

`deploy_selftest.py` gained five packaging checks: the refusal on a non-success
conclusion, the run URL in that refusal, an unreadable run log still releasing,
`-SkipCI`, `-CIGateOnly` (73 → 78 checks). The gate was exercised live against a
green commit, a repo that does not exist, and `-SkipCI`.

Twelve suites green on 3.12 and 3.14.

---

## 2.3.55 - 2026-12-01

### Fixed

- **`--bots b1,b9` ran b1 and dropped b9 without a word.** The launcher filtered
  the roster, and a key that does not exist just disappeared — so the run looked
  exactly like the one that was asked for.
  - An unknown key now refuses the whole order and names it:
    `no such bot(s): b9 — known: b1, b2, b3, b4`, exit 2. Same rule
    `modules.env_for()` already applies to fields.
- **`--guild notanid` ran nothing and reported zero.** `core.scope_ids()` keeps
  whatever it is handed, so a scope that is not an id matched no guild, every
  module did nothing, and the run looked like an empty server. The API already
  refuses that with a 400; the command line was the only way in and it was the
  one that stayed quiet.
  - A `--guild` part that is not numeric is refused by name (`got notanid`),
    exit 2. One bad id in a good list refuses the whole order and names only the
    bad one — a half-run scope is a scope nobody asked for.
  - `--guild ,,` (a comma string that yields no id) is refused rather than read
    as "every guild".
  - `--guilds` is accepted as a synonym for `--guild`; both spellings already
    floated around the codebase but only one parsed.
  - Short ids are still accepted on purpose: the panel's `guild_id_ok` owns the
    15–21 digit snowflake rule.

### Tests

`selftest_modules.py` gained ten checks: a bad bot key in a good list exits 2,
names the key and plans no child; a non-id guild does the same; one bad id in a
good list names only the bad id; a scope with no id exits 2; `--guild 123,456`
reports two guilds and passes `GUILD_IDS=123,456` down.

Twelve suites green on 3.12 and 3.14.

---

## 2.3.54 - 2026-12-01

### Fixed

- **Pasting a bad token showed a Python exception class and a raw dict.**
  `probe_account()` refused a junk token correctly and then passed the failure
  through as `f"{type(exc).__name__}: {exc}"`, which the panel printed as
  `RestError: GET /users/@me -> 401: {'message': '401: Unauthorized', 'code': 0}`.
  Adding a token is the first thing a buyer does.
  - New `explain_error()`: 401 → `Discord rejected that token (401) — copy it
    again from the app`; 403 → refused, may be locked or flagged; 429 → rate
    limited, try in a minute; any other status → `Discord answered <n>`;
    timeout → did not answer in time; connector → check the connection or a
    proxy setting; anything else keeps its type and text.
  - It reads `status` defensively, so a failure carrying a non-numeric status
    still produces a sentence instead of raising inside the error path.
  - Both `_snapshot_now()` and `_snapshot()` use it, so the token panel, the
    fleet rows and the hydrate path all speak the same way.

### Tests

`deploy_selftest.py` gained twelve checks: 401/403/429/500 each read as a
sentence and never name an exception class; a timeout says it did not answer; a
connector failure mentions the connection; a non-numeric status does not raise;
an unknown error keeps its own text. 61 → 73 checks.

Twelve suites green on 3.12 and 3.14.

---

## 2.3.53 - 2026-12-01

### Fixed

- **A brand push that landed reported "dropped" when the read-back behind it was
  rate-limited.** `api_brand` PATCHes, reads the guild back, and judges each
  field against it — but the read used the same unanswered call, so a 429 left
  `now = {}` and every field read `dropped`. The image bucket closes for minutes
  after a few icon changes, so this was the common case, not the corner: the
  operator re-sent a name that was already live.
  - New pure `brand_fields(payload, now, read_ok, skipped)`. With `read_ok` false
    every field reads `sent, not read back` and the line says
    `name + description sent, not read back (HTTP 429)`.
  - New pure `settings_fields(wanted, live)`: a key Discord does not send back
    reads `not reported`, never `dropped`.
- **The guild-switches route answered 502 for a change Discord had accepted.**
  A 429 on the read-back after a good PATCH became
  `Discord answered 429 reading the server`, status 502. It is now
  `ok: true` with `verification_level sent, not read back (HTTP 429)`. A 404
  (no bot can see the server) and a failed read-only refresh are still errors.
- All three reads — brand pull, brand apply, switches apply — now go through
  `discord_get()`, so they get the capped `retry_after` retry before any of this
  is decided.

### Tests

`selftest_api.py` gained eight checks on the two helpers: a failed read-back is
never a dropped field; a good one still says `landed`; an untaken field is still
`dropped`; a skipped field keeps its reason; a cleared about text lands on an
empty description; a matching switch is `landed`, a changed one `dropped`, an
unreported key `not reported`.

Twelve suites green on 3.12 and 3.14.

---

## 2.3.52 - 2026-12-01

### Fixed

- **Preview treated one rate-limit window as a broken feature.** With no server
  in the body it asked Discord for `GET /users/@me/guilds`, and a single 429
  became `guild list refused: HTTP 429` (502) — while the panel already held
  that list, one second old. Discord's 429 carries `retry_after`; the route
  never read it.
  - New `_preview_get()` retries once inside a capped wait (`retry_after`,
    clamped to 5 s). A non-429 status returns immediately; a window that stays
    shut is reported, never sat on. The same retry covers the channel list.
  - If the guild list is still refused, `cached_guild()` answers from the last
    good inventory and the preview goes out, with one warn line naming the
    status. With no inventory the 502 stands.
- **The sweep toast still counted unread servers as failures.** 2.3.49 fixed the
  summary sentence but `app.js` decided the toast colour from `!row.ok`, and an
  `unread: true` row is `ok: false` — so a budget stop turned the toast red
  while the line above it said `13 not read (budget spent)`. The filter is now
  `!row.ok && !row.unread`.

### Tests

`selftest_api.py` gained eleven checks: a short 429 is retried and a second
request is really made; a 500 is reported without a retry; a window that stays
shut is reported as 429 after exactly one retry; a junk `retry_after` still
retries; `cached_guild()` reads the first server, skips rows with no id, and
returns `None` for `None`, `{}`, `[]`, a junk `guilds` value and a list of
non-dicts. `deploy_selftest.py` gained one packaging check that `app.js` filters
unread rows out of the toast (60 → 61 checks).

Twelve suites green on 3.12 and 3.14.

---

## 2.3.51 - 2026-12-01

### Fixed

- **One wrong type in the config took down the whole deploy view.**
  `tools/deploy.py` reads config the operator can hand-edit and API replies from
  a remote, and coerced neither before calling `.strip()` / `.get()`.
  `operator_tokens()` runs on every hydrate, so `{"operator_token": 12345}`,
  `{"panel": "fast"}` or `{"panel": {"tokens": [{"token": 99}]}}` each produced
  a 500 on Deploy, Fleet and every view that asks for the guild list —
  `AttributeError: 'int' object has no attribute 'strip'` (or `'str' object has
  no attribute 'get'`).
  - New `_text(value)` helper (`str(value if value is not None else "").strip()`)
    used for `operator_token`, harvest entries, panel tokens and names, and the
    bot roster.
  - The `panel` block is only read when it is a dict.
  - `readable_name()` coerces too and skips containers: `str(["a"])` is
    `"['a']"`, which has letters in it and would have been shown as a name chip.
    A list where a name belongs now falls back to `account`.

### Tests

- **A 2.3.49 test counted a moving number.** The sweep-summary check asserted
  the literal `"8 not read"`, but how many servers a budget-limited sweep
  reaches depends on machine speed — Linux CI read `7 not read` and the build
  went red over a correct line. It now derives the count from the rows:
  `f"{len(unread)} not read" in line`. A new check also asserts the sweep's own
  `budget` sentence is never quoted as a mismatch reason.
- `deploy_selftest.py` gained six checks: four wrong-type configs through
  `operator_tokens()` and two wrong-type user records through `readable_name()`
  must all return their declared shape without raising. 54 → 60 checks.

Twelve suites green on 3.12 and 3.14.

---

## 2.3.50 - 2026-12-01

### Fixed

- **One wrong type in `"token"` stopped every module before it started.**
  `TOKEN = get_token()` runs at import in `functions/settings.py`, and the
  reader trusted the file: `(cfg.get("token") or "").strip()`. A hand-edited
  `config.json` holding `{"token": 12345}` raised
  `AttributeError: 'int' object has no attribute 'strip'` at import, so the run
  exited instantly with a traceback and no clue which field was wrong. The
  legacy `config.py` fallback had the same line and the same failure.
  - `get_token()` now coerces both sources: `str(cfg.get("token") or "").strip()`
    and `str(TOKEN or "").strip()`. A non-string token reaches the bot as its
    string form; a probe that cannot use it refuses it by name in that bot's
    line instead of killing the process.
- **Two bare `except:` clauses in `functions/settings.py`.** The config-path
  loop now catches `(OSError, ValueError)` — unreadable or not JSON, try the
  next location, exactly as if it were absent — and the legacy import catches
  `Exception`, so a broken `config` module returns `""` instead of aborting the
  import. Neither catches `KeyboardInterrupt` or `SystemExit` any more.

### Tests

`selftest_brand.py` gained four checks that write a real `config.json` with a
junk `token` (int, dict, list, bool) and read it through `get_token()`: each must
return a `str` without raising. The old build fails all four; the new build
passes 4/4. Suite is 51 → 55 checks. Twelve suites green on 3.12 and 3.14.

---

## 2.3.49 - 2026-12-01

### Fixed

- **A sweep stopped by its own budget read as twenty-five broken servers.**
  2.3.43 records a server the sweep never reached as `unread: true`, and
  `sweep_summary()` counted every `!ok` row as a mismatch. A budget stop
  therefore produced **`0/25 servers read back · mismatch: not read: the 150s
  sweep budget ran out`**, and the panel turns its toast red on `!row.ok` —
  telling the operator their servers were broken when the truth was that the
  sweep stopped asking.
  - Unread rows are now counted separately: `failed = [row for row in results if
    not row.get("ok") and not row.get("unread")]`.
  - All-reached sweeps still say `all ok`; a budget stop says
    `12/25 servers read back · 13 not read (budget spent)` with no `mismatch`;
    a sweep with both says both — `mismatch: … · 6 not read`.
  - The sweep's own `not read: …` sentence can no longer displace a real reason
    from the three-reason budget.

### Tests

`selftest_api.py` gained checks around the budget stop:

- real failures plus unread rows: the unread ones are counted (`8 not read`)
  **and** the real failure is still named;
- all-unread: `0/2 servers read back · 2 not read (budget spent)`;
- mixed: `mismatch: gone … · 1 not read`, and `not read: budget` never appears as
  a mismatch reason.

---

## 2.3.48 - 2026-12-01

### Fixed

- **A port line split across two pipe reads was never matched.** The shell
  learns the engine's port from `NUKECORD_PORT=<n>` on stdout:
  `backend.stdout.on("data", chunk => /NUKECORD_PORT=(\d+)/.exec(chunk.toString()))`.
  A pipe hands over whatever arrived, so `NUKECORD_PORT=5` / `1234\n` in two
  chunks matched nothing, the start promise never settled, and thirty seconds
  later the panel said *"backend did not report a port in 30s"* while the engine
  was serving that port. The match now runs over the last 256 bytes of
  everything printed (`tail = (tail + text).slice(-256)`).
- **`shell.openExternal` was called with any string the page asked for.**
  `setWindowOpenHandler` passed `url` straight to the OS: a `file:///…/x.exe`
  link or a custom protocol registered by another program launches that program
  from the panel. Only `http(s)` is opened now; everything else is denied.
- **The window could navigate off the engine.** `setWindowOpenHandler` only
  covers `target="_blank"`; a plain link navigated the whole window away from
  `127.0.0.1:<port>` and left a page with no engine behind it. `will-navigate`
  now refuses any other origin (malformed URLs are caught, not thrown) and hands
  `http(s)` to the real browser.

### Tests

`deploy_selftest.py` `[packaging]` gained three checks (51 → 54): the stdout
match accumulates, `openExternal` is reached only behind an `http(s)` test, and
the shell registers `will-navigate`. `node --check web/electron/main.js` clean.

---

## 2.3.47 - 2026-12-01

### Fixed

- **The body guard only guarded requests that said `application/json`.** The
  engine checks every POST body once, before a handler can read keys off it —
  but the check was wrapped in `wants_json = ctype == "application/json" or
  ctype.endswith("+json")`. `fetch(url, {method: "POST", body: "[]"})` sends
  **`text/plain;charset=UTF-8`**, so the guard was skipped, the handler ran its
  own `await request.json()`, got a list, and raised `AttributeError` on the
  first `body.get`:
  - `POST /api/spec` with `[]` → `500 Internal Server Error`
  - `POST /api/bots` with `true` → `500 Internal Server Error`
  - Measured on the built app: **23 of 48** junk posts (8 routes × 6 bodies, no
    JSON header) returned 500. Every POST route was reachable that way.
- The guard now parses whenever the method can carry a body, regardless of
  `Content-Type`: a non-object is `400 body must be a JSON object`, an
  unparseable body is `400 body must be JSON`, and an object posted as
  `text/plain` still runs. The payload decides, not the label on it.

### Tests

`selftest_api.py` — the guard block grew 9 → 24 checks:

- `[]`, `"x"`, `7`, `null`, `true` × `text/plain`, `application/octet-stream`
  and no `Content-Type` at all: each answers `400` **and the handler is never
  called**;
- an object posted as `text/plain` still runs;
- the malformed-JSON and decode-error checks still hold.

Live on the rebuilt app, the same 48 requests: **0 500s**, all `400` with a
reason.

---

## 2.3.46 - 2026-12-01

### Fixed

- **The other six env knobs had the same import-time crash.** 2.3.45 fixed
  `NUKE_RPS`; `NUKE_PROBE`, `SN_CHANNELS`, `SN_SECONDS`, `SN_CONCURRENCY`,
  `SN_FLOOD_CONCURRENCY` and `BOT_INDEX`/`BOT_COUNT` (in two modules) were read
  the same way and are documented the same way — typed by hand in
  `README.md`/`GUIDE.md`. Any non-numeric value raised before the module
  existed:
  - `SN_CHANNELS=lots` → `ValueError: invalid literal for int() with base 10:
    'lots'` — Super Nuke could not start, and because the same read sits at the
    top of `omega.py`, Omega could not start either;
  - `NUKE_PROBE=soon` → `core.py` does not import, which takes out **every**
    module, the governor and the fleet with it.
- **Two shared helpers in `core.py`**: `env_int(name, default, minimum=None,
  maximum=None)` and `env_float(name, default, minimum=None)`. Junk reads as the
  default, bounds are arguments so the clamp is stated once at the call site,
  and `OverflowError` is in the tuple so `inf` is caught alongside a word.
  `_env_ceiling()` from 2.3.45 is now one line over `env_int`; `super_nuke.py`
  and `omega.py` read all six knobs through it.
- Valid values behave exactly as documented; `0` still means "flood until
  stopped" for `SN_SECONDS`.

### Tests

`selftest_core.py` — `=== NUKE_RPS survives a bad value ===` grew into a sweep of
every knob (102 → 112 checks):

- `super_nuke` and `omega` imported in a **child process** with junk in all
  eight variables at once (`SN_CHANNELS=lots`, `SN_SECONDS=`, `BOT_COUNT=x`,
  `NUKE_PROBE=soon`, …), asserting exit 0 and `10.0 250 0 5 16 64 1 0`;
- `env_int`/`env_float` in-process: a real number, both clamps, junk, `inf`, a
  400-character string, a negative floored, an unset knob.

Old build: `ValueError: invalid literal for int() with base 10: 'lots'`. New
build: `imported 250`.

---

## 2.3.45 - 2026-12-01

### Fixed

- **A mistyped `NUKE_RPS` stopped every module at import.** `functions/core.py`
  read its ceiling with `Governor(int(os.environ.get("NUKE_RPS", "48")))`, and
  `NUKE_RPS` is documented in `README.md` and `GUIDE.md` as the operator override
  — so it is typed by hand, in a shell or an inherited environment. Any value
  that is not a plain integer raised before the module existed:
  `ValueError: invalid literal for int() with base 10: 'fast'`. `core` is
  imported by every module, so `NUKE_RPS=fast`, `12.5`, `` or `inf` meant **no
  module could start at all**, with a traceback pointing at a string rather than
  at anything the operator did in the panel.
  - `_env_ceiling(name, default)` clamps to 2..48 and reads junk as the default;
    `NUMBER_ERRORS`-style tuple includes `OverflowError` so `inf` is caught too.
  - `Governor` still clamps in its own constructor; a direct call is unaffected.

### Tests

`selftest_core.py` gained `=== NUKE_RPS survives a bad value ===` (93 → 102
checks):

- a real number is used, above the ceiling is capped, below the floor is raised;
- a word, an empty value, a float and `inf` all read as the default;
- a 40-digit number is capped, not raised;
- `core` is imported in a **child process** with `NUKE_RPS=fast` in its
  environment, asserting exit 0 and `rps == 48.0` — the break was at import, so
  the check has to be at import in a process that has not loaded the module yet.

Old build, for the record: `ValueError: invalid literal for int() with base 10:
'fast'`. New build: `imported 48.0`.

---

## 2.3.44 - 2026-12-01

### Fixed

- **A config that is not an object stopped every module at import.**
  `functions/settings.py` runs `TOKEN = get_token()` at import, and `get_token()`
  calls `load_config().get("token")`. `load_config()` returned whatever
  `json.load` produced, so a file that is valid JSON and not an object — `[]`,
  `[1, 2, 3]`, `"nuke"`, `17`, `null` — handed a list, a string, a number or
  `None` to `.get()` and raised `AttributeError` **during import**. Every module
  died at startup on a file the panel never wrote. `load_config()` now returns
  `_as_object(json.load(...))` on all three read paths, so a non-object document
  reads as an empty config, exactly like a missing one.
- **`1e400` in the config raised `OverflowError`, which no clamp caught.**
  JSON has no infinity literal but it does have overflow: `1e400` parses to
  `inf`, and `int(inf)` raises `OverflowError` — not `ValueError`, not
  `TypeError`, the two the clamps caught. `get_messages_per_channel()` and
  `get_webhook_burst()` both died on a config that held one.
  - `NUMBER_ERRORS = (TypeError, ValueError, OverflowError)`, the same tuple the
    web server uses, and `_clamp_int(value, minimum, maximum)` returning `None`
    for "no usable number here" so the reader can fall through to the next
    source: `omega`, then the top-level key, then the caller's default.
  - `get_int()` lost its bare `except:`, which assigned the default and then
    clamped it *outside* the guard — a string default raised `TypeError` from
    `min()`. The default now goes through the same clamp.
  - `speed_knob()` / `speed_float()` widen to `NUMBER_ERRORS`; a hand-edited
    preset can hold `inf` too.
  - A zero is still a number and clamps up to 1; a numeric string is still a
    number; junk is the only thing that falls through.
- `get_omega_config()` reads through the same `_as_object()` helper, so the
  "is this block an object" question has one answer in the file.

### Tests

`selftest_brand.py` gained `=== a hand-edited config does not stop a module ===`
(30 → 51 checks):

- five non-object documents all read as `{}`, and `get_int()` still answers;
- `messages_per_channel: 1e400` and `webhook_messages_per_channel: 1e400` fall
  back to the caller's default instead of raising;
- `omega.messages_per_channel: Infinity` is skipped, not raised;
- a usable value still wins over the default; `"12"` counts, `"lots"` falls
  back, `0` clamps to 1;
- a junk default lands on the floor instead of raising from `min()`.

Both holes were reproduced on the previous build first: `bad.json IMPORT FAILED
AttributeError 'list' object has no attribute 'get'` and `messages_per_channel
-> OverflowError: cannot convert float infinity to integer`. On the fixed file,
`bad.json` reads `{}` with the readers answering 9 / 30 / 5, and `inf.json`
answers all three defaults with the block still readable.

---

## 2.3.43 - 2026-12-01

### Fixed

- **A read-back sweep had no budget of its own.** `/api/verify_all` reads every
  named server back with one child process per server, **one at a time** — that
  part is deliberate, because children in parallel rate-limit each other. What
  was missing was a ceiling on the job: each read inherited the 45 s
  `VERIFY_TIMEOUT` and the loop walked all 25 ids regardless. A sweep of ids no
  bot can see therefore cost up to **18 minutes**, and for that whole window
  `VERIFY["busy"]` stayed true:
  - every other read-back answered **409** — the panel's own Verify button
    reported the sweep as busy, correctly, for eighteen minutes;
  - `supervisor_loop()` and `spawn()` refuse while `VERIFY["busy"]` is set, so a
    stale sweep also blocked starting a run.
  - The sweep now takes **one deadline for the whole job**: each read gets
    `min(VERIFY_TIMEOUT, left)`, and a server with less than
    `SWEEP_MIN_ATTEMPT` (3 s) remaining is recorded as not read instead of
    spending the budget on a corpse.
  - `VERIFY_SWEEP_SECONDS = 150.0`. Servers already read keep their answer —
    the sweep stops buying more, it does not throw away what it has.
  - Unread rows carry `unread: true` and the line
    `not read: the 150s sweep budget ran out`. `unread` is kept separate from
    the route's existing `skipped`, which means "past the 25-item cap" — two
    different facts, two different keys.
  - One warn log when the budget is spent:
    `[verify] sweep budget of 150s spent — 4 of 5 server(s) not read`.

### Tests

`selftest_api.py` gained `[a sweep is cut at its own budget, not per server]`:

- a 3.5 s sweep budget, ten fake guild ids, a stubbed child taking 0.25 s each;
- the sweep returns far inside `10 × VERIFY_TIMEOUT`;
- reached servers carry a verdict, the rest carry `unread: True` and a line that
  names the budget;
- `VERIFY["busy"]` is false on the way out, budget spent or not.

Ten checks. Live on the installed build: five ids, one real and four unknown to
Discord — **6.21 s**, one read, four `unread`, `busy` cleared, and the panel's
Verify button answered immediately afterwards.

---

## 2.3.42 - 2026-12-01

### Fixed

- **`/users/@me/guilds` was read as one page.** Discord caps that route at 200
  rows and takes `after` to continue. `rest.Client.guilds()` asked once and
  returned whatever came back, so for an account in more than 200 servers the
  list was silently truncated. Everything downstream believed it:
  - Deploy's guild picker lost the rest of the account's servers;
  - `hydrate()` built `guild_ids` from the truncated list, so a bot in a guild
    on page two read as **absent** — `missing_bots()` offered to grant it again,
    `present_count()` counted it as out;
  - `invite.confirm()` said the grant had not landed, for every bot, whenever
    the target guild sat on page two.
  - `guilds()` now pages with `after`, stops on a short page, on a page that
    added nothing new (a bot token's route ignores `after`) or on a repeated
    cursor, de-duplicates by id, and reads a non-list payload as no guilds
    rather than raising. Ten pages maximum.
- **One bot's dead socket aborted the whole grant batch.** `invite.grant()`
  only caught `RestError`, so a connection reset or a non-JSON body raised past
  it and the bots after that slot never got their grant — the opposite of the
  module's own promise. Each slot now records `FAIL <TypeName>: <msg>` and the
  batch continues.
- **`invite.py` reads a hand-edited file too literally.** `load_operator()`
  raised `KeyError` on a harvest entry without `token`, and `AttributeError` on
  a `valid` that was not a list or a `validation` that was not an object; a
  harvest file that was not valid JSON crashed the command. `fleet()` raised on
  a non-dict bot row, and ignored `bot_id` — the field the older GUI wrote — so
  a bot from an older config was skipped for having no `application_id`.
  `--guild` from `sandbox_lock.json` is now coerced to `str`, so an id stored as
  a JSON number no longer dies on `.isdigit()`.

### Tests

`deploy_selftest.py` gained three sections:

- `[guild list pagination]` — three pages of 200/200/5 are all read, the
  cursor is the last id of each page, nothing is counted twice; a server that
  ignores `after` is asked twice and no more; `None`, `True` and a dict payload
  all read as no guilds.
- `[fleet and operator reads survive a hand-edited file]` — a non-dict bot row
  is skipped, `bot_id` stands in for a missing `application_id`, `application_id`
  still wins, a broken harvest file falls back to the config token, a bot entry
  is not an operator.
- `[confirm reads the whole list]` — a guild on page two still confirms, an
  operator without the guild confirms nothing, a row with no `id` does not raise.

51 passed on 3.12 and 3.14 (was 35). Live on the workspace build: the first live
bot's `guilds()` still resolves in a single request (`2` guilds, all ids present,
no duplicates), so the paged loop costs a short list nothing.

---

## 2.3.41 - 2026-12-01

### Fixed

- **A timed-out cycle left its fleet running.** `autopilot.run_fleet()` waits on
  `nuke_fleet.py` with `subprocess.run(timeout=900)`. When that fires it kills
  that one process; the omega children are grandchildren to autopilot and
  Windows does not walk down a `TerminateProcess`, so every bot kept its gateway
  session and kept working the guild. The loop then moved on to the next cycle
  and started a second fleet on top of the first — no log, no owner, nothing to
  stop it short of killing the panel.
  - `nuke_fleet.py --max-seconds N` starts a watchdog in the fleet itself, which
    takes its own children down and exits `3`. That is the only process that
    knows its children, so it is the one that does the killing.
  - `autopilot.fleet_deadline()` gives the fleet `timeout - 20s` (never less than
    30), so it expires before autopilot's own timeout and the cycle sees a
    finished run instead of a corpse followed by orphans.
  - Ctrl+C in the fleet now takes the children down too (`exit 130`) instead of
    leaving them behind the interrupt.

### Tests

`selftest_autopilot.py` gained `[fleet deadline]`: the deadline sits 20 s inside
the caller's, a short timeout still gets 30 s, no timeout means no deadline; and
`nuke_fleet._expire` kills a live child, leaves an exited one alone, raises its
flag and waits its time.

---

## 2.3.40 - 2026-12-01

### Fixed

- **`verify.py --timeout` was per bot, not per read-back.** The panel runs the
  read-back as a child and kills it at `VERIFY_TIMEOUT = 45`, but the child gave
  each bot up to `max(8, min(20, timeout / bots * 2))` seconds — 20 s each with
  four bots. A fleet whose tokens could not see the guild spent 80 s on the
  sweep, was killed at 45, and answered `timed out after 45s` with no word about
  any bot. The one useful answer — which of them can actually see the server —
  was thrown away.
  - `verify.run()` now takes one deadline for the whole sweep and gives each
    attempt `min(per_bot, remaining)`; bots left after the budget is spent are
    recorded as `<key> <name>: out of time`.
  - A live bot on the roster still answers immediately, so the common case pays
    nothing for this.

### Tests

`selftest_api.py` gained `[verify.py spends its timeout on the sweep]`: a
stubbed probe that sleeps for its whole budget, `--timeout 1.0` and four bots —
the sweep returns in under 4 s, makes exactly one attempt with ≤ 1 s, and exits
1 instead of claiming a read-back.

---

## 2.3.39 - 2026-12-01

### Fixed

- **A phase could sit for eight minutes before sending anything.** `media.load_pool()`
  resolves up to 25 refs at the top of every phase that sends, one after
  another, each with a 20 s timeout of its own — and no ceiling on the total. A
  host that accepted the connection and then trickled was the usual way that
  happened, and the flood, webhook and thread phases all wait on it before their
  first message.
  - `media.POOL_SECONDS = 60.0` bounds the whole pool. Whatever resolved inside
    the budget rides along, the rest is logged (`pool budget spent at ref N/M`)
    and skipped.
  - The ref in flight when the budget runs out is cut with `asyncio.wait_for`
    against the time that is left, so the overrun is one ref, not the queue.
  - A partial pool is still remembered: `_POOL_KEY` is set either way, so the
    next phase does not stand in the same queue again.

### Tests

`selftest_media.py` gained `[the pool budget]`: with a stalled remote ref and a
0.2 s budget, `load_pool` returns in under 3 s, keeps the file that had already
loaded, logs `cut at the 0.2s pool budget`, returns the same pool object on the
next call, and never fetches the stalled ref twice.

---

## 2.3.38 - 2026-12-01

### Fixed

- **One dead token could hold the whole panel.** `deploy.hydrate()` probes every
  token before the fleet paints, and each probe went through `rest.Client`,
  whose retry budget is 20 attempts of up to 20 s plus its own 429 and 5xx
  sleeps — over an hour in the worst case. `hydrate()` also holds `STATE_LOCK`
  for the entire sweep, so a host that accepted the connection and then stalled,
  or a token parked on a long rate-limit bucket, queued every route that
  repaints behind it. Adding such a token from the panel hung `/api/tokens` the
  same way.
  - `deploy.PROBE_SECONDS = 45.0` bounds one snapshot end to end;
    `_snapshot()` is now the deadline and `_snapshot_now()` the network half.
    Cancelling it closes the client's aiohttp sessions on the way out.
  - A token that does not answer is a row with `no answer in 45s`, never a
    panel that never opens.

### Tests

`deploy_selftest.py` stubs the network half and checks both failure paths: a
snapshot that never returns is cut at the deadline (under 5 s in the suite)
and still carries the record shape, and a raising client becomes a row with
the message attached.

---

## 2.3.37 - 2026-12-01

### Fixed

- **A scoped run kept working in servers it was not pointed at.** `GUILD_IDS`
  filters the guild list a module reads once at startup, and every module's
  event handlers bypassed it: `on_guild_join`, `on_guild_channel_create`,
  `on_member_join`. Pick server A in the panel, and a bot invited to server B
  during the run would nuke it, flood its new channels, or ban its joins. In
  Loop the same handlers could also start a second wipe of a guild already being
  looped.
  - `core.in_scope(guild)` is the one question every handler now asks;
    `target_guilds()` and `scope_ids()` share the same definition.
  - Guarded: Nuke, Super Nuke, Loop, Total Purge, Silent Ban, Mass DM, Webhook
    Spam, and Omega's `on_member_join` (the other two Omega handlers already
    asked `_targeted`).
  - Loop keeps a set of guilds it is already looping, so a reconnect or a
    re-sent join cannot start a competing pass.

### Tests

`selftest_core.py` checks `in_scope` (empty scope, named guild, foreign guild,
an object with no id) and audits every `@bot.event` handler's AST for an
`in_scope`/`_targeted` call, so a handler added later without a guard fails CI.

---

## 2.3.36 - 2026-12-01

### Added

- **The build number is on screen.** The panel never said which version it was,
  so a screenshot or a bug report could not name the build. `/api/health` and
  `/api/state` carry `app_version` now, and the top bar prints it as a chip
  (`v2.3.36`) beside the connection dot.
  - The packaged server cannot read `web/electron/package.json` — it lives
    inside the asar — so the Electron shell passes `NUKECORD_VERSION` from
    `app.getVersion()`. A dev run falls back to the package.json in the tree.
  - A value that is not a version (or a missing one) hides the chip instead of
    printing junk.
  - `version: 1` in `/api/health` is the API shape and stays as it is.

### Tests

`selftest_api.py`: health and state carry a version that looks like one and
matches the tree; `NUKECORD_VERSION` wins when set, junk falls back to
package.json. Panel suite: the chip reads `v9.9.9-test` from the fixture and is
visible.

---

## 2.3.35 - 2026-12-01

### Fixed

- **A sweep of more than 25 servers claimed to have read them all.** `POST
  /api/verify_all` caps a sweep at 25 read-backs so one click cannot spend an
  hour on children, and the cap was silent: an operator with 31 servers read
  `25/25 servers read back · all ok`. The summary counts the whole inventory
  now — `25/31 servers read back (6 over the 25-item cap) · all ok` — the route
  returns `skipped`, and a post-run sweep logs the count at warn level before
  the children start.
- **A failed sweep pasted the same sentence once per server.** Each failing
  server contributed its whole reason, so 24 servers no bot could see produced
  a single line repeating "guild not visible to this bot" 24 times — unreadable
  in the toast and in the log. The summary names three distinct reasons at 80
  characters each and counts the rest: `mismatch: … (+21 more reasons)`.

### Tests

`selftest_api.py` checks a full sweep does not mention a cap, a capped sweep
names the skipped count and counts the whole inventory (`1/7`), repeated
reasons are named once, and a four-reason sweep lists three and counts the
fourth.

---

## 2.3.34 - 2026-12-01

### Fixed

- **A huge number on the arm route answered 500.** JSON has no bound on a
  number's size: `{"cycles": 1e400}` parses to `inf` in Python, and `int(inf)`
  raises `OverflowError`, which is not a `ValueError`. The cycle target,
  retry budget, arm, autopilot start and `attach_every` handlers all caught
  `(TypeError, ValueError)` only, so a number a client can type came back as
  `500 Server got itself in trouble` instead of a named 400. All numeric
  coercions in the panel read a shared `BAD_NUMBER = (TypeError, ValueError,
  OverflowError)` now, and the stored value never moves.

### Tests

`selftest_api.py` posts `float("inf")` at the cycle target, retry budget, arm,
autopilot start and `attach_every` routes and asserts a 400, a named reason, and
an unchanged stored value.

---

## 2.3.33 - 2026-12-01

### Fixed

- **A live bot token was left in `%TEMP%`.** `start_autopilot()` writes a config
  copy so autopilot can carry the operator's bot selection into each cycle. That
  copy holds every selected bot token, and it was written to
  `%TEMP%\opencode\web_autopilot_cfg.json` — a folder that outlives the app.
  Uninstalling Nukecord left a working token on disk, and anything that copies
  temp before sweeping it copied the token too. The copy now lives in the
  profile directory beside `config.json`, where the tokens already are, and the
  boot sequence deletes the file an older build left behind.

### Tests

`selftest_api.py` asserts the filtered config is written under the profile
directory and not under `TEMP`, and that a stale `%TEMP%` copy is removed.

---

## 2.3.32 - 2026-12-01

### Fixed

- **Loop's history verdict was its own tally.** Every run keeps the last line
  that says something about the work, and `autopilot.py` closes on a bookkeeping
  block: `cycles       : 1 (1 verified)`, `total pings  : 15`,
  `report       : C:\\…\\autopilot.jsonl`. The report path was already skipped;
  the padded tally rows were not, so a finished Loop cycle read
  `cycles       : 1 (1 verified)` in the history column instead of the line that
  said what the cycle did. Padded-column keys (`key      : value`) are
  bookkeeping and are skipped now. A module's own `clean: ban: {…}` or
  `[b1] [OMEGA] ban: {…}` has no padding before the colon and still lands, and
  `_classify` is untouched — a zero-failure summary is still not red.

### Tests

`selftest_api.py` asserts a tallied `cycles : N (M verified)` row is skipped,
the `cycle 1 ok · guild … · pings in sample` line is kept, and the `clean:` /
OMEGA lines stay green.

---

## 2.3.31 - 2026-12-01

### Fixed

- **A read-back that cannot start answered 500.** `_verify_child()` called
  `create_subprocess_exec` unguarded, so a missing interpreter or a quarantined
  `verify.py` raised `OSError` straight out of `POST /api/verify` — the panel's
  most-pressed button — with no file named. The route now answers 200 with
  `could not start the read-back: <reason>`, logs it, and writes a history row
  whose verdict is that sentence.
- **The run's own post-exit read-back could kill the log pump.** The same
  unguarded call ran after a run closed its row; the exception escaped the pump
  task, so the read-back never happened and the final state push never ran — the
  page never heard the run ended. It is wrapped now: a read-back is a courtesy
  on top of a finished run.
- **A junk timestamp in `verify.json` stopped the panel booting.** `load_verify()`
  runs at import and did `float(payload.get("at") or 0)`; `"at": "soon"` raised
  out of module import. The scalar goes through `_float_or()` now, like the
  per-guild badge loop already did.

### Tests

`selftest_api.py` gained the `OSError` read-back (200, not ok, reason in the
error, busy cleared, row written as a failure) and a `verify.json` holding junk
timestamps.

---

### Fixed

- **A text field too long for a command line answered 500.** A module field
  travels as `--set messages=<value>`; Windows refuses a command line past 32k,
  `create_subprocess_exec` raised `OSError(206)`, nothing caught it and
  `POST /api/module` returned `500 Internal Server Error` with no field name and
  no log line. `modules.TEXT_MAX = 4000` now raises
  `messages: 40000 characters — the limit is 4000`, which the route turns into a
  400 before the launcher is built; `run_module.py` applies the same rule to
  `--set`.
- **`spawn()` catches a child that cannot start.** A missing interpreter, a
  removed script or an over-long command line now returns
  `could not start the run: …` and logs which binary failed, instead of a 500.

### Tests

`selftest_modules.py` gained the at-limit and over-limit text checks with the
field named; `selftest_api.py` proves the 40k value is a 400 with nothing spawned
and that an `OSError` from `create_subprocess_exec` leaves a clean run slot and
no half-open history row.

---

### Fixed

- **The preview sent the guild id to Discord unfiltered.** `POST /api/preview`
  interpolated `guild` into `…/guilds/{id}/channels` and reported Discord's 404
  as a 502 `channel list refused` — a transport error blaming the network for
  the caller's typo, and `123/../../users/@me` is a different endpoint entirely.
  `GET /api/brand` and `POST /api/brand` had the same hole. All three are
  guarded by `guild_id_ok()` now and answer 400 before a session exists.
- **A 404 from the preview's channel list reads as what it is** — 404 `the bot
  is not in that server`, matching the brand pull, instead of a 502.
- **A config whose `omega` is not an object crashed the save.** `"omega":
  "fast"` parses; `POST /api/settings` then raised `'str' object does not
  support item assignment` (500), and `start_autopilot()` raised on
  `omega.get()`. `read_cfg()` repairs `omega` and `bots` shapes at the door.
- **A config whose JSON is not an object crashed every route.** `deploy.read_config()`
  returns `{}` for a list, number or bare string, so `read_panel()` and
  `write_panel()` survive a hand-edited file.
- **A run could start inside a read-back.** The loop held its own spawn while
  `VERIFY.busy`; a hand-pressed Nuke did not, rewrote the room under the reader
  and stamped a badge for a room that no longer existed. `spawn()` refuses with
  `a read-back is running — nuke after it finishes`.

### Tests

Three brand/preview refusals, a string-`omega` save, a string-`bots` fleet, a
spawn held during a read-back; `deploy_selftest.py` grew from 25 to 29 checks
for non-object configs.

---

### Fixed

- **Every route that takes a server id now checks its shape.** `guild_id_ok()`
  guarded the guild-settings card (2.3.26) and the arm handler plus the Loop
  button (2.3.27); `/api/verify`, `/api/nuke` and `/api/module` still spawned a
  Python child, logged in a bot and waited for `404 Unknown Guild`. All three
  answer 400 `that server id is not a discord id` now, before a process exists.
  `/api/verify` applies the check to the panel's stored `last_guild` too, so a
  hand-edited `panel.json` cannot arm a read of a server that is not a server.
- **The `verify_all` sweep filtered on type, not on shape.** It dropped dicts
  and empty strings, then swept a bare integer as-is — one bad entry cost a bot
  session and a 45-second ceiling, and the row it wrote described a failed read
  of a server that does not exist. The list is filtered to snowflakes before the
  25-item cap, so a sweep of `["abc", …25 real ids]` reads 25 servers, not 24.

### Tests

`selftest_api.py` gained refusals for all four routes; the suite's placeholder
ids became snowflake-shaped, and the modules stub inventory matches the ids it
asserts on.

---

### Fixed

- **The loop would arm against a server id that is not an id.** The arm
  handler validated the bot keys, the `all` flag and the cycles, then took
  `guild` verbatim — so `{"guild":"abc"}` armed, spawned a cycle, failed,
  retried, and paid an interval and a rate-limit slice every time to learn what
  a regex already knew. The 2.3.26 snowflake check now guards both the arm
  handler (400 before `sup.arm()`, nothing stored) and `start_autopilot()`,
  which covers the Loop button and the supervisor's own retry path in one
  place. `all: true` still bypasses it.

### Tests

`selftest_api.py` gained five checks; the 33 `"guild": "1"` placeholders in the
suite became valid-shaped ids.

- **A finished Loop row's verdict was its own report path.** `report       :
  C:\…\autopilot.jsonl` is the launcher's last line, so it hid `cycles : 1 (1
  verified)`. `verdict_text()` now skips a `key : <absolute path>` line.

---

## 2.3.26 - 2026-11-30

### Fixed

- **The guild-settings card asked Discord a question a regex could answer, and
  reported success for a server it could not read.** A junk id (`abc`, `42`, a
  dict repr) was used as a path segment on `/guilds/<id>`, spending a real call
  to learn it was 404 — and the read-back was `live = await res.json() if
  res.status == 200 else {}`, so the handler then answered `ok: true`,
  `"read only"`, with an empty guild object. `guild_id_ok()` refuses a
  non-snowflake with a 400 before any network; a 404 from the read is now a 404
  saying `no bot in the fleet can see that server`, and any other non-200 is a
  502 naming the status.

### Tests

`selftest_api.py` gained seven checks (snowflake shape, junk on POST, and the
two handler checks that used `"42"` as a throwaway id now use a real one).

---

## 2.3.25 - 2026-11-30

### Fixed

- **A valid save could be refused on Windows.** 2.3.24's atomic write ends in
  `Path.replace()`, which maps to `MoveFileEx` and fails with `PermissionError`
  while another process holds the destination open — and every module child and
  every read-back opens `config.json` for a few milliseconds. A save landing in
  that window answered 500 for perfectly good input. `atomic_write_json()` now
  retries the replace four times, 20 ms apart; any other `OSError` still raises
  immediately, and the fourth failure still raises so a caller never believes a
  write landed when it did not.

### Tests

`selftest_api.py` gained three checks against a `Path.replace` that raises
`PermissionError` twice then succeeds: the save is retried, the payload landed,
and no `.tmp` is left behind.

---

## 2.3.24 - 2026-11-30

### Fixed

- **A JSON save could be caught half-written by its own readers.**
  `Path.write_text()` truncates first, and every child reads `config.json` at
  start-up while `verify.py` reads it on every read-back — so a save landing in
  that window made a module die on the first key it wanted, which the
  supervisor counted as a failed cycle. `runs.json` and `verify.json` had the
  same window. All of them now go through `atomic_write_json()` (temp file in
  the same directory, then `replace()`), as does `deploy.write_panel()` and the
  filtered autopilot config.

### Tests

`selftest_api.py` gained four checks (valid output, no leftover temp, a failed
`replace()` raises, the live config survives that failure); `deploy_selftest.py`
gained one (no temp file after `write_panel()`).

---

## 2.3.23 - 2026-11-30

### Fixed

- **The verdict column showed discord.py transport noise.** A rate-limited run
  ends on `[WARNING ] discord.webhook.async_: Webhook ID … is rate limited`,
  and `verdict_text()` kept it as the last real line, so the history row said
  "rate limited" about a run whose actual result was further up. Lines carrying
  a discord.py logger name in a `[LEVEL ]` frame are skipped now; a module's own
  failure line still wins.

### Tests

`selftest_api.py` gained two skip cases (rate limit, gateway error) and one
control (`[NUKE] created 3, failed 1` is kept).

---

## 2.3.22 - 2026-11-30

### Fixed

- **Two spawns in the same tick both won.** `spawn()` checked `child_alive()`
  and then awaited `create_subprocess_exec`; a double-click (or a click racing
  the supervisor) passed the check twice, the second `RUN.update` overwrote the
  first child, and the first kept nuking with no row, no verdict and no way to
  stop it from the panel. `SPAWN_LOCK` serialises the check-and-spawn.

### Tests

`selftest_api.py` fires two `spawn()` calls in one `gather()` against a fake
child that stays alive and a 50 ms process-creation delay: one wins, one is
refused, one process is launched.

---

## 2.3.21 - 2026-11-30

### Fixed

- **The shell could run twice against one profile.** The backend binds port 0,
  so a second launch came up cleanly and shared `supervisor.json`, `runs.json`
  and `verify.json` with the first. Two supervisor loops, one second apart,
  each spawning its own fleet into the same guild — and two panels disagreeing
  about what was running. `app.requestSingleInstanceLock()` now quits the
  second copy before it spawns anything and focuses the window that is already
  open.

---

## 2.3.20 - 2026-11-30

### Fixed

- **The loop could spawn into its own read-back.** The post-run read-back
  happens after `note_exit()`, which has already set `next_at`. With a short
  interval the next cycle started while the read was still sampling the guild,
  so the badge described a room the next cycle had rewritten.
  `supervisor_loop()` now holds the spawn while `VERIFY["busy"]`, says so once,
  and re-decides on the next tick — `decide()` does not consume `next_at` when
  it answers `spawn`, so nothing is lost.

### Tests

`selftest_api.py` drives the real `supervisor_loop()` with a stubbed
`asyncio.sleep`: a busy read-back produces zero spawns, the tick after it
produces one.

---

## 2.3.19 - 2026-11-30

Three more wrong answers from the control plane, all in the same neighbourhood.

### Fixed

- **`/api/log?since=abc` was a 500.** The cursor went straight into `int()`.
  It is a 400 saying `since must be a number` now, and a negative cursor floors
  at `0` ("everything") instead of raising.
- **A read-back could race an armed loop.** `/api/verify` and
  `/api/verify_all` only checked `child_alive()`, so a read that started in the
  gap between cycles sampled a room the next cycle was rewriting and stamped a
  badge for a room that no longer existed. Both answer `409 the loop is armed —
  disarm it before reading back` now. The supervisor's post-run read-back is a
  separate path and still runs.
- **A sweep trusted every item in its guild list.** `str()` turned `None` into
  `"None"` and a dict into its repr, spending a 45-second verify child on an id
  Discord has never heard of. Only strings and ints survive the list now.

### Tests

`selftest_api.py` gained eleven checks: junk/negative/missing/blank cursors, a
cursor past a line, the armed refusals with the badge map untouched, the
read-back after disarming, and a mixed junk guild list reading only its real
ids.

---

## 2.3.18 - 2026-11-30

`0` means "until stopped" in the supervisor, so anything that quietly turned a
cycle count into `0` turned a bounded run into an endless one. Two ways in, both
closed.

### Fixed

- **A junk cycle count armed an endless run.** `spec_from()` ran the target
  through `_int_or`, which answers `0` for a string it cannot parse, so
  `{"cycles": "ten"}` armed with `cycles_target 0` and spawned autopilot with
  `--cycles 0`. It is a 400 saying `cycles must be a number` now.
- **A negative target cleared the target to forever.** `{"action": "target",
  "cycles": -2}` clamped to `0`, which the panel reads as "runs until stopped".
  It is a 400 saying `cycles must be 0 or more`, and the stored target
  survives the refusal. The arm and legacy autopilot routes use the same
  `clean_cycles()` helper.

### Tests

`selftest_api.py` gained six checks across the three routes, including that a
refused arm leaves the supervisor disarmed and the stored target intact.

---

## 2.3.17 - 2026-11-30

The loop expected an icon the config could never produce. Every cycle failed on
`no guild icon`, healed into the same failure, and burned the retry budget on a
guild that was never going to get one.

### Fixed

- **The autopilot expected branding the config cannot land.** `spec_from()`
  defaulted `expect_icon` and `expect_topics` to `True` while the panel sent
  neither, so a clean run was held to an icon it never set and topics it never
  wrote. `brand_expectations(cfg)` asks what this config can produce: the icon
  is expected only when `server_icon_path` resolves to a file or a bundled
  fallback exists (and never under `keep_branding`), topics only when
  `channel_topic` has text.
- **The command box would have overridden the new default.** `build_spec()`
  hard-coded both flags to `True`; it uses the same helper now.
- **An armed spec from an older build inherited "expect everything".**
  `start_autopilot()` falls back to `brand_expectations()` instead of `True`
  for a spec that predates the keys.
- **Arming again after a finished target spawned an endless run.** `arm()`
  kept the previous run's counters, so a second 1-cycle arm found
  `cycles_ok >= target`, `remaining()` answered 0, and autopilot was spawned
  with `--cycles 0` — until stopped. `arm()` resets the counters, the learned
  channel ceiling and the restart flag now; a panel restart still resumes from
  disk without calling `arm()`.

### Tests

`selftest_api.py` gained fifteen checks covering each icon source,
`keep_branding`, a blank topic, an explicit body value, the command box, an old
spec through `start_autopilot()` with the spawned argv recorded, and a re-arm
after a finished target. `selftest_supervisor.py` gained eight checks for the
arm reset.

---

## 2.3.16 - 2026-11-30

A hand-edited config with a numeric token took the whole state endpoint down.
The roster coerces what it reads now.

### Fixed

- **`bot_roster()` crashed on a non-string token or name.** `"token": 7` raised
  `AttributeError` on `.strip()` during `/api/state`, so the panel opened to a
  500 with no fleet and no explanation. Both fields are read through `str(...)`
  now, and every name the panel renders is a string.
- **`operator_tokens()` trusted the harvest file's shape.** A non-object entry
  or a `validation` block of the wrong type raised on `.get`. Entries that are
  not objects are skipped and a non-object validation block is treated as
  empty.

### Tests

`selftest_api.py` feeds `bot_roster()` a config holding a numeric token, a
numeric name, a blank token, a flat string and a null name; it must return the
two real tokens, coerced, with string names.

---

## 2.3.15 - 2026-11-30

A string is truthy, and the flag it landed on means every server the fleet is
in. `{"all": "false"}` armed a fleet run. It is a 400 now.

### Fixed

- **A non-boolean `all` armed every server.** `/api/nuke`, `/api/module` and
  `/api/supervisor` arm read the flag with a truthiness check, so `"false"`,
  `"no"` or an object counted as yes. All three require a real boolean now and
  answer `all must be true or false` otherwise. The panel always sent one, but
  a saved snippet or a client bug could turn a single-server run into a fleet
  run.

### Tests

`selftest_api.py` gained three checks, one per route: a string `all` is a 400
and never reaches a spawn or an arm.

---

## 2.3.14 - 2026-11-30

2.3.12 fixed the body for seven routes and missed the eighth. Guild Settings
has been reading `{}` on every Save since 2.3.11, and the strip kept a dead
run's rate lit. Both are fixed.

### Fixed

- **Guild Settings never saw its own body.** `POST /api/settings/guild` still
  guarded with `request.can_read_body`, which is False after the app-wide
  guard parses the payload, so every Save arrived as `{}` and answered "pick a
  server first". It uses `request_body()` now, like the other routes.
- **The meters kept a finished run's rate lit.** `msg_s` and `bans` were never
  cleared when the child exited, so the strip read "12.4 m/s" as live with
  nothing running. `pump()` zeroes both and clears the phase on exit; the ping
  total stays because it is the run's own count.
- **`/api/spec` crashed on a non-string sentence.** `{"text": 7}` was a 500
  from `.strip()`; it is a 400 saying `text must be a string`.
- **A `bots` string was walked character by character.** `/api/autopilot`,
  `/api/nuke` and `/api/module` now share `bots_from_body()`, so a value that
  is not a list is a 400 instead of a run built from letters.
- **A junk retry budget silently reset to 20.** `/api/supervisor` `retries`
  with `"lots"` replaced the operator's budget and answered ok. It is a 400
  now, and the stored budget is untouched.

### Tests

`selftest_api.py` gained twelve checks, including a request stub whose
`can_read_body` is False — the exact state the guard leaves behind — so the
Guild Settings regression cannot come back unnoticed, and a fake child driven
through `pump()` that proves the strip goes back to idle when a run exits.

---

## 2.3.13 - 2026-11-30

Four routes answered a type slip with a 500. They answer with a 400 and a
reason now, and a media list that cleans to nothing no longer wipes the pool
and reports success.

### Fixed

- **A pasted token of the wrong type crashed the handler.** `POST /api/tokens`
  and `POST /api/bots` with `{"action":"add","token":7}` called `.strip()` on
  an int and returned 500. Both now check `isinstance(token, str)` and answer
  `token must be a string`. The token-based `remove` in `/api/bots` reads it
  through the same check, so a bad body is a 404 for a bot that does not exist.
- **A junk supervisor body crashed the handler.** `{"action":"target",
  "cycles":"x"}` was a 500 from `int()`; it is now a 400 saying
  `cycles must be a number`, and a numeric string still sets the target.
  `{"action":"arm","spec":7}` and `{"spec":{"bots":7}}` were 500s from `.get`
  on an int; the spec must be an object and `bots` must be a list before
  `resolve_bots()` sees it — a string used to arm one "bot" per character.
- **A media list with nothing usable wiped the pool and said ok.**
  `{"media":[7,{}]}` cleaned to `[]` and was written over the operator's
  references with a 200. A non-empty list that cleans to nothing is now a 400;
  an explicit `[]` still clears the pool.

### Tests

`selftest_api.py` gained ten checks: each new 400 with its exact message, the
disarmed supervisor after a refused arm, a numeric-string cycle target, the
media refusal and the explicit clear, and the token type guard on both routes.

---

## 2.3.12 - 2026-11-30

2.3.11 fixed the 500s and broke every POST body in the process. Caught live,
fixed, and this build proves the body arrives.

### Fixed

- **The guard consumed the body and every guarded handler saw an empty one.**
  aiohttp's `request.can_read_body` is `not payload.at_eof()`; once the
  app-wide guard parsed the body, that turned False. Seven routes used
  `await request.json() if request.can_read_body else {}`, so after 2.3.11
  `/api/settings`, `/api/module`, `/api/nuke`, `/api/verify`, `/api/preview`,
  `/api/content` and `/api/supervisor` silently acted on `{}` — the panel's
  Save did nothing, a module run ignored its guild and bots, Verify read the
  last guild instead of the picked one, and `arm` answered 200 without arming.
  `request_body()` checks the headers (`Content-Length`, chunked encoding)
  instead of payload state; aiohttp caches the bytes, so `request.json()`
  still returns the object the client sent.

### Tests

- `selftest_api.py` drives `request_body()` with a consumed payload, a bodyless
  POST, a chunked body and a non-object body.

---

## 2.3.11 - 2026-11-30

A POST body of `[]` answered 500 on ten routes, and on two of them it did
something worse than fail.

### Fixed

- **A JSON body that is not an object is a 400, not a 500.** Every POST route
  read keys straight off `await request.json()`, so a client that sent `[]`,
  `"x"`, `7` or `null` hit AttributeError and got "500 Internal Server Error".
  A dozen routes did this, including `/api/settings`, `/api/tokens`,
  `/api/nuke`, `/api/module`, `/api/bots` and `/api/panel`.
- **The same malformed body could start real work.** `body or {}` turned a JSON
  array or null into an empty dict, so `POST /api/verify []` ran a live
  read-back and `POST /api/preview []` sent a real message to the guild. The
  guard now validates the body once, before any handler can act on it, and
  every route added later inherits the check.

### Tests

- `selftest_api.py` drives the middleware with a list, string, int, null and
  bool body and asserts each is refused before the handler runs, that a JSON
  object still reaches it, that a non-JSON content type is still a 400, and
  that a decode error raised inside a handler is still mapped.

---

## 2.3.10 - 2026-11-30

A live Mass DM sent its message and the panel recorded zero pings, a silent ban
recorded zero bans, and every history row's verdict read `b1  exit 0`.

### Fixed

- **Mass DM counts its DMs as pings.** The module reports `done — 120 DMs`,
  which neither the panel's parser nor the launcher's counter knew, so a run
  that messaged every member showed `pings: 0`. Both accept the `N DMs` shape
  now, singular included.
- **Silent Ban counts its bans.** `12 banned, 0 failed` was never read, so the
  bans chip stayed at zero after a wave. `BANNED_RE` reads the sentence and the
  high-water rule keeps a later `0 banned` from lowering it.
- **A history row's verdict is the last thing the run said about the work.**
  The launcher always ends with its own bookkeeping — `b1  exit 0`, the
  `finished in` banner, the pings table — so the detail pane's verdict column
  read `b1  exit 0` after every module run. `verdict_text()` skips the
  launcher's tally and the modules' hello/goodbye lines and keeps the last real
  one: `done — 120 DMs`, `no targets — walked 5 member(s)`, `sent 1,200
  messages`.
- **An oversized media file is refused before it is uploaded.** The server
  already answered 413, but only after the whole file had crossed the socket.
  The panel checks the cap the server reports (`content.limits.bytes`) first
  and says `huge.png is 9.0 MiB - the pool takes 8.0 MiB per file`.

### Tests

- `selftest_api.py` covers the DM shape, the silent-ban sentence (including a
  later zero and a "banning 40" plan line), and `verdict_text()` across the
  launcher's bookkeeping and the modules' own lines.
- `selftest_modules.py` covers `done — N DMs` in the launcher's counter.
- `tools/uitest/run.cjs` uploads a 9 MiB file and asserts it is refused by
  name and cap, no bytes are sent, and it never enters the pool.

---

## 2.3.9 - 2026-11-30

A finished module run left the panel saying "unverified" about the room it had
just rebuilt, and a body that was not JSON answered with a 500.

### Fixed

- **Every live single-guild module run now reads its guild back.** Only the
  Nuke path did, so after Super Nuke, Total Purge, Omega, Webhook Spam or Chaos
  Mode the deploy card fell back to "unverified" and the history row carried no
  facts. The run's own read-back fills the badge and stamps the row. Nuke is
  still held to the configured channel budget; every other module is only
  looked at, so its own budget can never paint a successful run red. Clean Exit
  is skipped — its leave path removes the bot, and reading the guild back would
  report "not found" for a run that did exactly what it was told.
- **A body that is not JSON is a 400, not a 500.** Every POST route started
  with `await request.json()` and let the decode error escape, so a text/plain
  or truncated payload produced "500 Internal Server Error" and a stack trace
  in the log. A middleware maps the decode failure to a JSON 400 once, for
  every route and every route added later.
- **A run's facts are the six the panel renders.** The read-back was stamped on
  the row raw, so the detail pane said "0 pings sampled" while the badge said
  10, and every row carried the guild's full role list. One `compact_facts()`
  now feeds both the verify row and the run row.
- **A same-version stale installer is refused.** `npm run dist` exited 0 on
  2.3.9 while NSIS never ran: `win-unpacked` was fresh and the setup still held
  the previous build under the same version string, so the version guard passed.
  `release.ps1` now also refuses a setup older than the payload it should
  contain.

### Tests

- `selftest_api.py` covers `read_back_plan`: nuke claims, a module looks, a
  stopped / failed / dry / clean / all-guild run is skipped, and the middleware
  turns a decode error into a 400 with a reason.

---

## 2.3.8 - 2026-11-30

A live webhook run sent 120 messages and the panel recorded zero.

### Fixed

- **The webhook and loop reports use an em dash, not a hyphen.** The modules
  print `done — 120 webhook messages` and `cycle done — 3 channels, 12
  messages`. Both the panel's parser and the launcher's counter matched only
  `-`, so a webhook run recorded `pings: 0` on a live run that sent 120 and the
  loop module was not counted at all. Both accept `-`, `–` and `—` now.
- **Loop reports per cycle, so its run was the biggest cycle.** The launcher
  keeps one high-water mark per bot for cumulative totals, and a loop cycle is
  not cumulative. Cycle counts are now summed per bot and compared with the
  bot's best running total, so three cycles of 12 read 36.
- **`release.ps1` could ship the previous installer under a new tag.** A build
  that stops halfway leaves `Nukecord-Setup.exe` on disk under the same name.
  The script now checks the setup's own version resource against the tag and
  refuses before creating anything.

### Tests

- `selftest_api.py` feeds both dash forms for a webhook report and the loop's
  cycle wording.
- `selftest_modules.py` asserts an em-dash webhook report counts, that two loop
  cycles add up per bot, and that the module's stop line changes nothing.

---

## 2.3.7 - 2026-11-30

A two-bot run that sent 14 messages reported 8.

### Fixed

- **The fleet total was the busiest bot, not the fleet.** `run_module.py` fans
  out one child per bot and relays each child's lines; the panel's parser kept a
  single high-water mark across all of them, so a two-bot run that sent 6 and 8
  read `pings 8`. The launcher now keeps one high-water mark per bot and prints
  `total pings : N` at the end — the same shape `nuke_fleet.py` already used —
  and the panel reads that as the authoritative number.
- **The panel did not read `total pings : N` at all.** The fleet launcher and
  the autopilot child both print that line, and the regex wanted `<n> pings`, so
  the fleet's own summary was ignored. `TOTAL_PINGS_RE` reads it now, and it
  arrives last, so it wins the high-water mark.

### Tests

- `selftest_modules.py` drives the launcher's counting offline: a nuke report,
  a later smaller report (which must not win), an Omega dict, a webhook run, a
  super nuke, a loop cycle, a thousands separator, and the sum across bots.
- `selftest_api.py` asserts the panel reads `total pings : 8,400` over the
  busiest bot's row.

---

## 2.3.6 - 2026-11-30

The pings chip counted zero while the log said twenty.

### Fixed

- **`pings sent` only understood the word "pings".** A live nuke printed
  `[NUKE] sent 20 messages`; the parser's regex wanted `<n> pings`, so the run
  history recorded `pings: 0`. Every module words it differently — a nuke says
  `sent N messages`, a webhook run says `done - N webhook messages`, Omega and
  the fleet report `'messages': N` or `'pings': N` inside a phase dict — and all
  of them are read now.
- **The chip is a high-water mark.** Counts arrive in fragments: a nuke prints
  its total once, then Omega keeps printing phase dicts for steps that sent
  nothing. Plain assignment let the last, smallest line win. `_bump()` only
  raises a counter, so the total a run reported stays until the run reports
  more.

### Tests

- `selftest_api.py` feeds each module's real wording — nuke, webhook, Omega
  dict, super nuke, thousands separator — and asserts the parsed count; then
  asserts a later empty phase does not lower the chip, a bigger count still
  raises it, and `'banned': N` raises the ban counter.

---

## 2.3.5 - 2026-11-30

The History detail promised a verdict and never had one.

### Fixed

- **The `verdict` column was always `—`.** `close_run()` stamped the end time,
  the exit code, the pings and the bans, and never wrote `line` — the field the
  detail pane renders as the verdict. Every row opened on the same dash, which
  reads as a control that does not work rather than a run that said nothing.
  The value is the last thing the child printed, capped at 240 characters, so a
  purge row says `[b1] [PURGE] gateway closed — exiting` and a crash keeps the
  line it died on.
- **A nuke row never carried what the read-back found.** The detail pane has a
  `facts` line — channels, roles, topics, members, sampled pings — and nothing
  wrote it, so it never appeared. The result of the post-nuke verify is now
  stamped onto the row that claimed it, which is also the only place it
  survives: the Deploy badge is overwritten by the next verify of the same
  server. The row lands a moment after the run closes, so a state broadcast
  follows the write and an open panel shows it without a reload.

### Tests

- `selftest_api.py` asserts the last child line is stored, capped at 240
  characters, and left empty (not `None`) for a silent run; that read-back facts
  land on the row, survive an empty read-back, and that a missing row is a
  no-op rather than a traceback.

---

## 2.3.4 - 2026-11-30

A killed panel left a module running against Discord.

### Fixed

- **A hard-killed panel orphaned its run.** `/api/stop` kills the process tree,
  but a panel that dies without running any code — Task Manager, a crash, an
  updater replacing files — reaches none of it. A live `omega.py` was found
  still running two hours after the panel that started it was gone, holding a
  gateway session with nobody watching it.
  Every run is now assigned to a Windows job object created with
  `KILL_ON_JOB_CLOSE`: when the engine process exits, the OS terminates
  everything still in the job, including the per-bot children the launcher
  spawned. No handler has to run for it to work.
- **The engine outlived its window.** Electron kills the backend on a clean
  quit; a hard kill closes no pipes and sends nothing. The engine now receives
  the panel's pid in `NUKECORD_PANEL_PID` and exits within three seconds of that
  pid disappearing, which in turn closes the job handle above. A dev server
  started by hand has no panel pid and is not watched.

### Tests

- `selftest_api.py` creates the job once and reuses it, adopts a child process
  and asks the OS whether it joined, refuses a pid that does not exist without a
  traceback, and runs the watchdog in a child process against a missing panel
  pid — asserting a clean exit, no invented output, and a decision on the first
  tick. Without the env value the watchdog stands down.

---

## 2.3.3 - 2026-11-30

Every module run in History said `guild —`.

### Fixed

- **The command box ranked help text over names.** Typing `pu` listed the `log`
  command first - its description is "Show the live output ring", which contains
  the letters - and put Total Purge underneath it. Matches are scored now:
  exact name, then name prefix, then name substring, then alias, and a hit in a
  description only when nothing better exists. Ties keep catalogue order, so the
  list does not reshuffle between keystrokes.
- **A module run never recorded its server.** `open_run()` fills a row's guild
  from `_auto_verify_guild()`, and that only knew `--guilds`. The fleet launcher
  passes `--guilds`; every module launcher passes `--guild` -
  `run_module.py --guild 1574582874718609468`. All ten modules therefore wrote
  an empty guild into history, and a run you cannot place afterwards is a
  notification, not a record. Both spellings are read now, in both forms:
  `--guild X`, `--guild=X`, `--guilds X`, `--guilds=X`.
- **History named servers by id.** The run row, its detail pane and the run spec
  modal all printed `1574582874718609468`. All three resolve through
  `guildLabel()` now: the server's name, plus the six-character id tail when two
  servers share a name, and the raw id when the server has left the fleet.

### Tests

- `selftest_api.py` opens a module-shaped argv and asserts the row carries the
  guild; a second case covers the `--guild=` form.
- The panel suite asserts the newest history row names its server instead of its
  id, and that a partial name (`pu`) puts the name hit first in the command box.
- The content-save toast check reads the recorded toast log instead of racing the
  2.6 s DOM node - it was the one remaining assertion that could fail on a slow
  read-back alone.

---

## 2.3.2 - 2026-11-30

A clean Omega run painted six of its twelve phases red.

### Fixed

- **A purge counted already-absent channels as failures.** Deleting a parent
  channel takes its threads with it, so a wipe that fans out over both answers
  `404 Unknown Channel` for the threads — something that is already gone, which
  is the goal state. `call()` counted every one as a failure: a live Omega purge
  reported `{'channels': 32, 'deleted': 9, 'failed': 23}` and printed 23 lines
  of `gone: 404` for a guild it had just emptied.
  `call()` grows `gone_ok=True` for deletes: a `NotFound` returns the new
  `GONE` sentinel, which `bounded_map` counts as done. A `Forbidden` is still a
  failure — refusal is not disappearance. Every delete path passes it: `nuke`,
  `loop`, `super_nuke`, `purge` (wipe, lockdown, tick), `omega` (channels,
  invites, roles, emoji, stickers, webhooks), `webhook`, `clean`.
- **The log classifier read a count as a verdict.** `_classify` marked any line
  containing `failed` as red unless it matched `fail(ed)?[=:]?\s*0` — and a
  phase dict prints `'failed': 0`, with a quote between the word and the colon,
  so the zero-check never matched. A live Omega run finished `exit 0` with
  `purge`, `create`, `flood`, `ban`, `god` and `dm` all painted red, which
  teaches the operator to ignore red.
  The classifier now reads every failure count in the line — `failed: 0`,
  `'failed': 0`, `failed=0`, `0 failed` — and only a non-zero count is red. A
  bare failure word with no number beside it (`create failed`, `Traceback`)
  stays red. `errors: 0` is clean too, and `ok=25 fail=0` is not read as
  twenty-five failures.

### Tests

- `selftest_core.py` — `gone_ok` turns a 404 into `GONE`, does not retry, counts
  as done in `bounded_map`, and does not forgive a `Forbidden`.
- `selftest_api.py` — five lines that report zero failures stay out of red, and
  five that genuinely failed (including `created 4, failed 2`) stay red.

### Live

Four modules were driven end to end through the panel against a disposable
guild while chasing this, each with a real fleet and real Discord traffic:

| module | result |
|---|---|
| Super Nuke | 4 bots, 10 channels claimed as four slices, 163 pings, `exit 0` |
| Webhook Spam | 2 bots, 480 webhook messages, `exit 0` |
| Total Purge | `deleted 8/8`, rebranded, 1 lockdown tick, `exit 0` |
| Omega | all twelve phases, 69.8 s, `exit 0` |

---

## 2.3.1 — 2026-11-30

A config deleted by hand came back as a file holding nothing but the panel.

### Fixed

- **A half-written config never healed.** `read_config()` returns `{}` when the
  file is missing, and `write_panel()` merges the panel block into that base — so
  deleting `config.json` and pressing Save wrote a ~41-byte file with no brand
  name, no channel budget and no omega block, and because the file then existed
  nothing ever restored the rest. Everything downstream ran on engine defaults
  and the operator's module toggles were gone.
  The server now heals at startup: `ensure_config()` reads the shipped seed and
  adds every top-level key the live file is missing, **additively**. Values the
  operator set are never overwritten, a complete config is not rewritten, and a
  second pass is a no-op. One log line names how many keys were filled.

### Tests

- `selftest_api.py` — a missing config is filled from the seed; a partial file
  gets only its absent keys; an operator's own `server_name` and panel block
  survive; a complete config reports zero; a second pass changes nothing.
- Proven live: a 41-byte file (`{"panel":{"dry_run":true,"tokens":[]}}`) became
  1,488 bytes on boot, `server_name` came back as `nuked`, channels as `100`, and
  `dry_run` stayed `true`. Log: `[config] filled 20 missing key(s)`.

---

## 2.3.0 — 2026-11-30

The retry ladder was a constant. Now it is a dial, twenty by default.

### Added

- **Crash retries are configurable.** A crashed cycle used to be retried
  forever: `attempts` incremented on every non-zero exit and the backoff pinned
  at ten minutes, with no ceiling and no way to see the number. Twenty is now
  the default budget, `0` means the first crash ends the loop, and the limit
  caps at 200 so a typo cannot park a guild overnight.
- **Loop view: a `Crash retries` field and a `Set retries` button.** The budget
  can be changed on a loop that is already armed — the next crash uses the new
  number without re-arming. An empty field is refused rather than sent as `0`,
  because zero is a decision, not a typo. The `retry in` stat reads
  `12s · 4/20` so the operator can see the budget being spent.
- **`POST /api/supervisor {"action": "retries", "retries": N}`.**

### Fixed

- The supervisor could crash-loop a guild indefinitely. It now stops after the
  budget, disarms, writes `exit N · 20 retries spent` into `last_error`, logs
  one line, and `next_move` says how to recover.
- The log line reads `retry 7/20` instead of a bare `retry 7`, and a budget of
  one reads `1 retry spent`, not `1 retries spent`.
- **A killed child reported `exit 4294967295`.** Windows returns the unsigned
  form of `-1`; the supervisor now normalises it, so the panel and the log say
  `exit -1`.
- **Reset counters left the crash on the record.** The counters went back to
  zero while `last_error`, `backoff_s` and `last_exit` kept the old failure, so
  a cleared run still read as broken. Reset now clears all four and leaves the
  retry budget alone.

A clean cycle still forgives the whole budget, and pressing **Stop** still costs
no attempt.

### Tests

- `selftest_supervisor.py` — default is twenty; a crash spends one and names the
  budget; a clean exit forgives it; a custom budget of three stops on the
  fourth crash with no retry promised; zero stops on the first; the budget can
  move while armed; negative floors, junk falls back to twenty, absurd caps; an
  unsigned kill normalises to `-1`; a budget of one reads singular; and Reset
  clears the crash, the backoff and the last exit without touching the budget.
- `selftest_api.py` — the budget is part of the spec, clamped the same way, and
  the route moves it on a live supervisor.
- Panel suite: **276 checks**, including that `Set retries` sends the number the
  field shows and that an empty field is refused.

---

## 2.2.9 — 2026-11-30

A profile had three home directories. Pointing the panel at another one leaked
the first one's supervisor.

### Fixed

- **state followed the wrong profile.** The supervisor picked its state file
  from `NUKECORD_DATA` (or the repo's `NukeBotConfig`), tokens from
  `deploy.CONF`, and runs / verify / media from `config_path().parent`. In the
  packaged app all three resolve to `%APPDATA%\Nukecord` so nothing showed, but
  setting `CONFIG_PATH` alone — a second profile, a test fixture, a portable
  copy — left the supervisor reading the *previous* profile: its guild spec, its
  bot list, its cycle history and ping totals. That is one customer's run data
  appearing in another's panel.
- **`NUKECORD_DATA` did not move the config.** Rebinding `deploy.CONF` at
  startup left `deploy.CONFIG_PATH` pointing at the old default, so the config
  could be read and written outside the data directory it had just been told to
  use. Masked in production because Electron sets both variables to the same
  path.

All four surfaces now come from one helper, `state_home()`, which is the config
file's own directory. One profile is one directory.

### Tests

- `selftest_api.py` — a new section repoints `CONFIG_PATH` at a fresh directory
  and asserts the supervisor, runs, verify and media all land inside it, and
  that nothing is written beside it. Against the old code the suite dies at
  that section; against the fix it is green.
- 12/12 suites on 3.12 and 3.14, panel suite 266 checks.

---

## 2.2.8 — 2026-11-30

The packaging suite assumed the vendored runtime was checked out. CI is not.

### Fixed

- **`selftest_package.py` failed on a clean checkout.** `web/electron/runtime/`
  is gitignored — a vendored interpreter built into place, absent from CI — and
  the new suite asserted it existed. Both CI jobs on 2.2.7 went red for it. The
  runtime is now reported as `skip` when absent, and its interpreter and
  `Lib/site-packages` are only asserted when it is present. The filters, which
  are the part that must hold everywhere, are asserted unconditionally.

Both branches are proven locally: with the runtime in place and with it renamed
away, `selftest_package.py` exits 0.

---

## 2.2.7 — 2026-11-30

The installer carries source, not the bytecode of whoever last ran the tests.

### Fixed

- **`__pycache__` rode into the installer.** `extraResources` copies `tools/`,
  `functions/`, `server/`, `ui/` and the frozen runtime wholesale, so every
  `.pyc` a local suite run left behind was packaged: stale bytecode compiled by
  a Python the customer may not have, with absolute build paths inside, and
  roughly 185 KB of growth per test session. All five source entries now carry
  a filter — `["**/*", "!**/__pycache__", "!**/__pycache__/**", "!**/*.pyc"]`.

### Added

- **`tools/selftest_package.py`** — asserts every packaged source path resolves,
  every source directory is filtered, and the bundled runtime has its
  interpreter and `Lib/site-packages`. Run by `selftest_all.py` like every other
  suite.

### Also

- The guide now states the bundled runtime is Python 3.14, and that the
  installer is filtered source rather than source plus caches.

---

## 2.2.6 — 2026-11-30

Two runs opened in the same millisecond were the same row. CI caught it.

### Fixed

- **run rows could share an id.** `open_run()` built the id from the clock in
  milliseconds plus the pid, so two rows opened inside the same tick were
  indistinguishable — and `close_run()` matches by id, so it stamped whichever
  came first. In practice runs are seconds apart; the new interrupted-row test
  opens two rows back to back and did it inside one tick on Python 3.12, which
  is how it surfaced. Ids now carry a process-local counter
  (`<ms>-<pid>-<n>`), and verify rows use the same counter with the `-v` tail.
  The rest of the fix is a guard: two rows opened back to back must have
  different ids, and closing the second must stamp only the second.

### Tests

- `selftest_api.py`: id uniqueness, close-the-second-stamps-the-second, the
  first row staying open, then interrupted-row repair. Green on 3.12 and 3.14.
- UI suite: **266 checks**, unchanged and green.

---

## 2.2.5 — 2026-11-30

A run the panel did not get to finish no longer claims to still be running.

### Fixed

- **a run left open by a dead panel showed "running" forever.** The server owns
  every child it spawns, so a fresh process cannot have a live run. On startup,
  `mark_interrupted_runs()` stamps any row with no end time as `interrupted`
  and gives it an end, and the panel renders `interrupted` instead of a
  duration and a code that never arrive. The detail says `the panel closed
  before this run finished`. One log line names how many rows were repaired.

### Tests

- `selftest_api.py`: an open row is repaired once, gets an end time, a finished
  row is untouched, and a second pass changes nothing.
- UI suite: **266 checks**, including an interrupted row rendering `interrupted`
  and the history never saying `running`.

---

## 2.2.4 — 2026-11-30

Pressing Stop is not a failure, and the panel no longer says it is.

### Fixed

- **a stopped run was recorded and painted as a crash.** `/api/stop` kills the
  process tree, so the launcher exits `1` — and `pump()` logged that as `bad`
  and stamped `code: 1` on the history row. The supervisor counted it too:
  attempts, backoff, and a `last_error` of `exit 1`, from the operator pressing
  a button. Now `RUN["stopped"]` is set by `/api/stop` (and the Autopilot stop
  path), `pump()` logs `stopped by operator after Ns` at warn level, the row is
  stamped `stopped: true` with the exit code kept for the record, and the
  supervisor's `note_exit(..., stopped=True)` clears attempts/backoff instead of
  arming a retry. The UI renders `stopped` in place of the red code, and the
  row detail says `you pressed Stop · exit 1`.
- **no read-back after a stop.** A flood ended on purpose leaves the guild
  half-built; verifying it reported the operator's own choice as a mismatch.
  A stopped run now skips the automatic read-back and still clears stale badges.

### Also

- **`GUIDE.md` and `tools/selftest_core.py` had mojibake** — every em dash was
  `â€”`, from a UTF-8 file being read as cp1252 and written back. Repaired to the
  original characters; the diff against v2.2.0 is only the intended edits again.

### Tests

- `selftest_api.py`: a stopped row is stamped, keeps its exit code, and a plain
  `exit 1` is still not a stop.
- `selftest_supervisor.py`: a stopped exit records no crash, clears attempts,
  backoff and `last_error`, and schedules nothing.
- UI suite: **263 checks**, including a stopped row rendering `stopped` and not
  counting as bad, and its detail explaining the ending.

---

## 2.2.3 — 2026-11-30

Every button in the window now has a handler, and the suite can prove it.

### Fixed

- **the Refresh button in the Modules header did nothing.** It promised to
  re-read the fleet and the module catalogue and had no `click` listener at all.
  It now re-reads with `?force=1` and says so.
- **`tools/brave-bridge/cdp-driver.cjs`** takes an options argument on
  `evaluate()`, so a check can ask for the DevTools command-line API when it
  needs `getEventListeners()`. Off by default — the page is driven like a hand
  drives it, not like a debugger inspects it.

### Added

- **`tools/uitest/audit.cjs`** — walks every view and reports controls with no
  listener on any ancestor. Buttons are strict (a dead button fails the audit);
  inputs and selects are listed as advisory, because most are read when a button
  in the same panel is pressed. Current state: **no dead buttons**, 22 advisory
  fields.
- **`tools/uitest/console-watch.cjs`** — reload the page and print every
  exception. A top-level throw in `app.js` stops every binding after it, so the
  symptom is always "the button does nothing" and never "the page is broken".
- **`tools/uitest/eval-cmd.cjs`** — one expression with the command-line API on,
  which is what `getEventListeners()` needs.
- **the UI suite fails on a dead button.** It asks the page for every `button`
  in every view and asserts each one has a click handler on itself or an
  ancestor. That is the regression guard for the whole class, not just the two
  that were found.

---

## 2.2.2 — 2026-11-30

The target picker in the Modules view now picks a target.

### Fixed

- **the server dropdown was a painted control.** `#mod-guild` had no `change`
  listener at all, and every render wrote `S.modGuild` back over the selection,
  so a pick lasted until the next paint and a run always went to the first
  server in the list. Found by driving the installed build: the scope line, the
  spec and the launcher argv all named the guild that happened to be first, no
  matter what had been picked. The handler is bound once at load, beside the dry
  run switch, and the pick survives the render.
- **the run spec printed the bare server name.** With two servers sharing a name
  the confirm dialog said `target · faggot` and could not tell you which one was
  about to be hit. Picker rows, the scope note and the spec now share one
  `guildLabel()` helper, so all three say `faggot · 457858`.

### Changed

- **`tools/uitest/run.cjs`** drives the picker now: pick the second server,
  assert the scope note follows, assert the pick survives a repaint, switch back.
  259 checks.

---

## 2.2.1 — 2026-11-30

Two servers with the same name are two servers, and the panel now says so.

### Fixed

- **the module picker offered two identical rows** when the fleet sat in two
  servers sharing a name — the disposable range guild and the operator's own
  guild, both called the same thing. The scope line then named the target and
  could not tell you which one a run was aimed at. Every row now carries the
  last six digits of its id when the name is not unique, and the scope line
  uses the same label.
- **`selftest_core.py` could fail on the probe assertions by one attempt.** The
  window was 20 ms and `asyncio.sleep` on Windows returns on the 15.6 ms timer
  tick, so a sleep could come back before its own deadline and the next attempt
  took the sibling path instead of spending a probe: three attempts on one
  runner, four on another. The count assertions now run with a zero window; the
  shared-window behaviour keeps its own block.

### Changed

- **`tools/uitest/state.json`** carries two servers with the same name, so the
  collision is exercised on every UI run rather than only in production.
- **`tools/uitest/probe.cjs`** — read a live window over CDP from the command
  line: `node tools/uitest/probe.cjs 9444 "document.title"`. `@file.js` reads the
  expression from a file, which is what PowerShell needs to keep its quotes.

---

## 2.2.0 — 2026-11-30

The 250-channel wall is gone. Every module has now been run against a live
Discord server through the same launcher the panel uses.

### Fixed

- **channel create after a mass wipe built one channel and then refused for a
  day** — three separate causes, all measured on a real guild:
  - discord.py's `Ratelimit.acquire` refuses a bucket on window length before
    it looks at `remaining`. A live create answered `limit: 2000,
    remaining: 1550, reset-after: 80279s`, and the client locked itself out of
    that bucket for 22 hours without sending a packet. The advertised window is
    now capped while tokens remain; a genuinely empty bucket still waits out its
    real reset.
  - the long-bucket probe kept one timestamp per label, so the first worker got
    a window and every worker that landed inside it was handed a silent
    give-up. The window is shared now: whoever hits the closed bucket opens it,
    everyone else waits it out and retries with them. Probes stay bounded at two
    windows per label.
  - a mass delete poisons the create route for a few seconds. Nuke and Super
    Nuke settle between the delete pass and the create pass (`create_settle`,
    eight seconds).

  Measured after the fix: 250/250 channels, zero failures, 160 s on one bot;
  63 s and 1,761 pings across a four-bot fleet.
- **Silent Ban** could find nobody on a cold member cache and said nothing.
  It reads the full member list, falls back to the cache, and prints what it
  walked and why each member was skipped.
- **Chaos Mode** granted the all-permissions role to bot accounts and skipped
  humans. It reads the full member list and grants to humans only.
- **A bot outside the picked server** connected, found an empty scope and closed
  in silence, so a four-bot run looked like a three-bot run. Every module now
  names its scope and says when it has nothing to do.
- **Omega** printed seven `Future exception was never retrieved` tracebacks per
  run. Gone with the bucket cache fix.
- **A run that lost calls** still printed `complete`. It now reports how many
  calls were abandoned and why.

### Added

- **`tools/selftest_chaos.py`** — 14 offline checks for the god-role grant.
- **`tools/live_range.py`** gained `serial` and `reopen`, the two probes that
  separated a real rate limit from a client-side one.
- **`tools/strip_admin.py`**, **`tools/unban.py`**, **`tools/small_omega_config.py`**
  — live-test helpers: drop a bot's administrator permission so Silent Ban has
  a target, lift a ban so a bot can be re-invited, and clone the config with a
  small Omega budget.

### Changed

- **`selftest_core.py`** grew 24 checks covering the bucket cache, the shared
  probe window, the scope line and the give-up report. `selftest_all.py` is
  11 suites, all offline.

---

## 2.1.1 — 2026-11-29

The Modules view can plan a run before it starts one.

### Added

- **dry run in the Modules view** — a switch in the scope bar. While it is on the
  note reads `dry run`, the spec says *plan only, nothing is sent*, and the
  confirm button reads `Dry run <module>`. The request carries `dry_run: true`,
  so the launcher prints the argv it would have started and exits without
  touching a token. `/api/module` already accepted the flag; the panel had no
  way to ask for it, which left the command line as the only preview.

### Changed

- **README** points at the two sections that do most of the work — §6.2 Modules
  and §6.4 Fleet — and lists `tools/modules.py` / `tools/run_module.py` in the
  layout.

---

## 2.1.0 — 2026-11-29

Every original module is now reachable from the window, under the name it
shipped with, and a bot token alone is enough to reach a server.

### Added

- **Modules view** — ten cards, one per original attack: Nuke, Super Nuke, Loop,
  Total Purge, Silent Ban, Chaos Mode, Mass DM, Webhook Spam, Clean Exit, Omega.
  Each card shows only the knobs that module reads, with the engine's own
  bounds, and a scope bar for the server and the bots. `1`–`7` switch views;
  Modules is `2`.
- **`tools/modules.py`** — the catalogue the panel paints and the launcher runs.
  Name, tag, summary, detail, fields, env names, defaults and bounds live in one
  table, so a card and the process behind it cannot drift.
- **`tools/run_module.py`** — the launcher: `--module`, `--bots`, `--guild`,
  `--config`, `--set key=value`, `--dry-run`. One child per bot, `[b1]` prefixed
  relay, exit 1 if any child fails. It is the single child the control plane
  tracks, so Stop still kills the whole tree.
- **`GET /api/modules`**, **`POST /api/module`**, **`POST /api/bots`** — the
  catalogue, a scoped run, and the token flow.
- **Command palette** — typing in the box opens a list of every command and
  every module with its description. Arrow keys move, `Tab` completes, `Enter`
  runs, `Escape` closes. `purge` now finds **Total Purge** instead of nothing.
- **Add a bot token from Fleet** — paste, identify, invite. Accept the invite in
  a server and it appears in Deploy; no operator account involved. `Invite`,
  `Check` and `Remove` sit on every bot card.
- **`tools/selftest_modules.py`** — the catalogue against the scripts on disk,
  plus a dry run of all ten modules through the launcher.

### Changed

- **`core.target_guilds()`** — every module now honours `GUILD_IDS` instead of
  walking `bot.guilds`, so a run started from the panel cannot escape the server
  that was picked.
- **Server rows include bot-only guilds** (`operator: false`, marked *bot only*
  in the grid). Before this, a config with four tokens and no user session
  showed zero servers.
- **`/api/module` requires an explicit scope** — a `guild` or `all: true`.
  Nothing implicitly means "every guild".
- **The Autopilot view is titled Loop.** `autopilot` and `auto` stay working
  commands; the supervisor and its config keys are unchanged.

### Fixed

- **The panel threw on boot.** `renderModules()` ran before the module fetch had
  answered and read `S.modBots.has(...)` on `null`, so every fresh window showed
  a `state failed` toast and skipped the rest of the first paint. The set is now
  initialised and the renderer cannot throw on it.
- **`/api/modules` returned 500 when hydrate had never succeeded.** The handler
  read `state.get("accounts")` from an empty placeholder instead of the hydrated
  document; a fleet that could not be read now answers 200 with no servers.
- **Verify / Verify all looked broken on a fresh install.** They were disabled
  with no explanation: a clean config has no operator account and no servers, so
  there was nothing to read. Both now carry a `title` saying why, and the empty
  grid points at Fleet and the bot-token path.

---

## 2.0.0 — 2026-11-28

First packaged release. Download `Nukecord-Setup.exe` from
[Releases](https://github.com/kamiiezf-beep/Nukecord/releases/tag/v2.0.0).

### Added

- **Electron window** driving a local Python backend. `npm start` from
  `web/electron`, or the installer.
- **`/api/spec`** — turns a sentence ("nuke 40 channels 3 messages with b1 and
  b2") into the exact spec the supervisor runs, with the same clamps the
  sliders use.
- **Speed presets** wired end to end: `normal`, `fast`, `max`, and
  `describe_speed()` in the log so a run says which one it used.
- **Sandbox** — `tools/sandbox.py snapshot | restore | diff` for a guild's
  identity, channels, roles and emoji, icon bytes included.
- **`tools/release.ps1`** — headless GitHub Release publish without `gh`.
- **`GUIDE.md`** — install, tokens, every config key, every panel view, every
  module, the HTTP API, Discord's measured limits, publishing.
- **CI** — every push runs the suites on Python 3.12 and 3.13, the seed guard
  on its own job, and a syntax pass over the shipped scripts.

### Fixed

- **The installer was shipping the operator's credentials.** The packaged
  build copied `NukeBotConfig/config.json` in as `seed/config.json` — the live
  root token, four bot tokens, and local file paths, in every download. It now
  ships `web/electron/seed/`: empty token, no bot cards, no panel account, no
  paths, two generic sample images. `tools/selftest_seed.py` fails the suite if
  that regresses.
- **`NukeBotConfig.example.json` was somebody's setup** — real application IDs,
  the operator's bot names, a panel selection naming a bot that no longer
  existed. Rewritten as a complete template.
- **`/api/spec` disagreed with itself.** `bot_count` was floored at 1 while the
  summary and `per_cycle` counted the resolved list, so an empty pick reported
  "1 bot" and "0 bot(s)" in the same object. `effective_bot_count()` counts the
  launcher's real fallback — the whole roster when nothing is picked.
- **The installed app reported "GitHub, Inc. / Electron 33.4.11".**
  `signAndEditExecutable` covers signing *and* the version-resource rewrite;
  turning it off for the missing certificate turned off both. Turning it on
  makes electron-builder unpack `winCodeSign`, whose macOS symlinks Windows
  refuses without Developer Mode. `web/electron/stamp-exe.cjs` now drives
  `rcedit` from `build.afterPack` instead.
- **The UI suite flaked on a toast.** A 2.6 s toast raced the dismissal timer
  in the read-back assertion. Assertions read a `MutationObserver` log now.
- **Two suites only passed on the machine they were written on.** One hardcoded
  the repo path; the other compared an unresolved temp path to a resolved one.
  Both found by CI on its first run.

### Known limitations

- The installer is **unsigned**. SmartScreen shows "Unknown publisher" on first
  run — More info → Run anyway. Signing needs a certificate.
- **No LICENSE.** `package.json` says `UNLICENSED`; all rights reserved.
- Discord caps channel creation around 16 in a burst before a multi-hour 429,
  so a 250-channel rebuild in a single run is not possible.
- Uninstalling does **not** delete `%APPDATA%\Nukecord` — config, media and run
  history survive a reinstall.
