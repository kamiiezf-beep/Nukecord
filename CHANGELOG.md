# Changelog

Everything that shipped, newest first. Versions are the GitHub release tags.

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
