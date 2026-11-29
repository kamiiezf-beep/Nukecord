#!/usr/bin/env node
/**
 * launch-browser — start any Chromium-family browser with the debugger on.
 *
 * `ensure-cdp.cjs` is for the operator's machine: it restarts their real Brave
 * from the taskbar pin so the UI suite drives the browser they actually use.
 * That is the wrong tool for CI, where there is no Brave, no pin, and nothing
 * to preserve. This script finds whatever Chromium is installed and starts it
 * headless on a throwaway profile.
 *
 *   node tools/uitest/launch-browser.cjs            # port 9333
 *   node tools/uitest/launch-browser.cjs --port 9400
 *
 * Exits 0 once /json/version answers, 1 if no browser could be found. Leaves
 * the browser running; kill it by pid from the printed line, or let the job
 * end take it.
 */
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const PORT = Number(
  process.argv.includes("--port")
    ? process.argv[process.argv.indexOf("--port") + 1]
    : process.env.BRAVE_DEBUG_PORT || 9333
);

function candidates() {
  const local = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
  const programFiles = process.env.PROGRAMFILES || "C:\\Program Files";
  const programFilesX86 = process.env["PROGRAMFILES(X86)"] || "C:\\Program Files (x86)";

  const windows = [
    [local, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"],
    [programFiles, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"],
    [programFiles, "Google", "Chrome", "Application", "chrome.exe"],
    [programFilesX86, "Google", "Chrome", "Application", "chrome.exe"],
    [local, "Google", "Chrome", "Application", "chrome.exe"],
    [programFiles, "Microsoft", "Edge", "Application", "msedge.exe"],
    [programFilesX86, "Microsoft", "Edge", "Application", "msedge.exe"],
  ].map((parts) => path.join(...parts));

  // Linux runners: plain names, resolved by PATH below.
  return [...windows, "brave-browser", "google-chrome", "chromium", "chromium-browser", "microsoft-edge"];
}

function resolveExecutable() {
  const override = process.env.NUKECORD_BROWSER;
  if (override) {
    if (!fs.existsSync(override)) throw new Error(`NUKECORD_BROWSER points at nothing: ${override}`);
    return override;
  }
  for (const candidate of candidates()) {
    if (path.isAbsolute(candidate) ? fs.existsSync(candidate) : which(candidate)) {
      return path.isAbsolute(candidate) ? candidate : which(candidate);
    }
  }
  return null;
}

function which(name) {
  const pathVar = process.env.PATH || "";
  const exts = process.platform === "win32" ? [".exe", ".cmd", ""] : [""];
  for (const dir of pathVar.split(path.delimiter)) {
    if (!dir) continue;
    for (const ext of exts) {
      const full = path.join(dir, name + ext);
      if (fs.existsSync(full)) return full;
    }
  }
  return null;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitForDebugger(timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      if (response.ok) return await response.json();
    } catch {
      // not listening yet
    }
    await sleep(250);
  }
  return null;
}

async function main() {
  const exe = resolveExecutable();
  if (!exe) {
    console.error("launch-browser: no Chromium-family browser found");
    console.error("  set NUKECORD_BROWSER to a path, or install Chrome/Edge/Brave");
    return 1;
  }

  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "nukecord-cdp-"));
  const args = [
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    "--headless=new",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--window-size=1400,1000",
    "about:blank",
  ];

  const child = spawn(exe, args, { detached: true, stdio: "ignore" });
  child.unref();
  console.log(`launch-browser: ${path.basename(exe)} pid ${child.pid} on :${PORT}`);

  const info = await waitForDebugger();
  if (!info) {
    console.error(`launch-browser: :${PORT} never answered`);
    return 1;
  }
  console.log(`launch-browser: ${info.Browser}`);
  console.log(`launch-browser: profile ${profile}`);
  return 0;
}

main()
  .then((code) => process.exit(code))
  .catch((error) => {
    console.error(`launch-browser failed: ${error && error.stack ? error.stack : error}`);
    process.exit(2);
  });
