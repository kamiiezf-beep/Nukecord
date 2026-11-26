#!/usr/bin/env node
/**
 * ensure-cdp — guarantee the debugger is reachable on the operator's real Brave.
 *
 * Three outcomes, all of them leaving the bench drivable:
 *   alive       port 9333 already answers; do nothing
 *   launched    Brave was not running; start it from the taskbar pin
 *   relaunched  Brave was running without the flag (started from a stale
 *               shortcut); restart it from the pin
 *
 * The taskbar pin carries `--remote-debugging-port=9333` and
 * `--restore-last-session`, so a launch from it comes up drivable with the
 * previous tabs back. A launch from anywhere else does not — that is the
 * failure this repairs.
 *
 *   node tools/brave-bridge/ensure-cdp.cjs
 *   node tools/brave-bridge/ensure-cdp.cjs --quiet
 */
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const PORT = Number(process.env.BRAVE_DEBUG_PORT || 9333);
const BASE = `http://127.0.0.1:${PORT}`;
const PIN = path.join(
  process.env.APPDATA || "",
  "Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar\\Brave.lnk",
);
const QUIET = process.argv.includes("--quiet");
const WORKING_SET = path.join(__dirname, "working-set.json");

const say = (line) => {
  if (!QUIET) console.log(line);
};

function ps(command) {
  return execFileSync("powershell", ["-NoProfile", "-Command", command], { encoding: "utf8" }).trim();
}

async function cdpVersion(timeoutMs = 2500) {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const response = await fetch(`${BASE}/json/version`, { signal: controller.signal });
    clearTimeout(timer);
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

async function pageTargets() {
  try {
    const response = await fetch(`${BASE}/json/list`);
    const all = await response.json();
    return all.filter((t) => t.type === "page");
  } catch {
    return [];
  }
}

const braveRunning = () =>
  Number(
    ps("(Get-Process brave -ErrorAction SilentlyContinue | Measure-Object).Count") || "0",
  ) > 0;

const closeBrave = () =>
  ps(
    "Get-Process brave -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | ForEach-Object { $null = $_.CloseMainWindow() }",
  );

const forceKillBrave = () => ps("Stop-Process -Name brave -Force -ErrorAction SilentlyContinue");

function launchFromPin() {
  // A .lnk must go through Start-Process. This runs synchronously on purpose:
  // a detached spawn returns before the shell has actually launched anything,
  // which reads as a silent no-op.
  ps(`Start-Process -FilePath '${PIN}'`);
}

async function waitForCdp(timeoutMs = 45000) {
  const started = Date.now();
  for (;;) {
    const version = await cdpVersion();
    if (version) return { version, elapsed: Date.now() - started };
    if (Date.now() - started > timeoutMs) return null;
    await new Promise((resolve) => setTimeout(resolve, 900));
  }
}

function readWorkingSet() {
  try {
    const raw = fs.readFileSync(WORKING_SET, "utf8");
    const list = JSON.parse(raw);
    return Array.isArray(list) ? list.filter((u) => typeof u === "string" && /^https?:/.test(u)) : [];
  } catch {
    return [];
  }
}

/** Reopen saved tabs over CDP. There is no CLI flag that survives a force kill. */
async function reopenWorkingSet(skipUrls) {
  const wanted = readWorkingSet().filter(
    (url) => !skipUrls.some((open) => open.startsWith(url.split("/").slice(0, 4).join("/"))),
  );
  const opened = [];
  for (const url of wanted) {
    try {
      const response = await fetch(`${BASE}/json/new?${encodeURIComponent(url)}`, { method: "PUT" });
      if (!response.ok) continue;
      const target = await response.json();
      opened.push(target.url || url);
    } catch {
      // one dead tab is not worth failing the launch
    }
  }
  return opened;
}

async function main() {
  const alive = await cdpVersion();
  if (alive) {
    const pages = await pageTargets();
    say(`alive — ${alive.Browser}, ${pages.length} page target${pages.length === 1 ? "" : "s"}`);
    for (const page of pages) say(`  ${page.url}`);
    return { state: "alive", pages: pages.length };
  }

  const wasRunning = braveRunning();
  if (wasRunning) {
    say("brave is up without the debugger — restarting from the pin");
    closeBrave();
    await new Promise((resolve) => setTimeout(resolve, 8000));
    if (braveRunning()) {
      forceKillBrave();
      await new Promise((resolve) => setTimeout(resolve, 4000));
    }
  } else {
    say("brave is not running — launching from the pin");
  }

  launchFromPin();
  const ready = await waitForCdp();
  if (!ready) {
    console.error(`cdp never came up — check the pin target: ${PIN}`);
    return { state: "failed" };
  }

  say(`cdp up in ${ready.elapsed}ms — ${ready.version.Browser}`);

  // A relaunch never brings the tabs back on its own: force kill loses the
  // session file, and --restore-last-session only covers a clean close.
  const before = await pageTargets();
  const reopened = await reopenWorkingSet(before.map((page) => page.url));
  for (const url of reopened) say(`  reopened ${url}`);

  const pages = await pageTargets();
  for (const page of pages) say(`  ${page.url}`);
  return {
    state: wasRunning ? "relaunched" : "launched",
    pages: pages.length,
    reopened: reopened.length,
  };
}

main().then(
  (result) => process.exit(result.state === "failed" ? 1 : 0),
  (error) => {
    console.error(`ensure-cdp failed: ${error && error.message ? error.message : error}`);
    process.exit(1);
  },
);
