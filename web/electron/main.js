/*
 * main.js — the Electron shell.
 *
 * Owns exactly one thing the browser cannot: the Python backend process. It
 * spawns the server, waits for the `NUKECORD_PORT=` line, and loads that
 * origin. Every button in the UI is a call to that server; nothing about the
 * engine lives here.
 */

const { app, BrowserWindow, shell, dialog } = require("electron");
const { spawn, execFile } = require("child_process");
const path = require("path");
const fs = require("fs");

let backend = null;
let window = null;
let shuttingDown = false;

/* One shell owns the profile.
 *
 * The backend binds port 0, so two instances both come up and neither notices
 * the other. They then share supervisor.json, runs.json and verify.json: two
 * supervisor loops, each one second apart, both deciding the same spec is due
 * and both spawning a cycle into the same guild. A second launch is a request
 * to see the panel that is already open, not to run the nuke twice. */
const ownsProfile = app.requestSingleInstanceLock();
if (!ownsProfile) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!window) return;
    if (window.isMinimized()) window.restore();
    window.show();
    window.focus();
  });
}

const ROOT = app.isPackaged
  ? path.join(process.resourcesPath, "..", "..")
  : path.resolve(__dirname, "..", "..");

/* The packaged app ships a frozen config; the live one lives in APPDATA so a
 * portable exe run from a read-only location still has somewhere to write. */
function ensureConfig() {
  const home = path.join(app.getPath("appData"), "Nukecord");
  fs.mkdirSync(home, { recursive: true });
  const live = path.join(home, "config.json");
  if (!fs.existsSync(live)) {
    const seed = app.isPackaged
      ? path.join(process.resourcesPath, "seed", "config.json")
      : path.join(__dirname, "..", "..", "NukeBotConfig", "config.json");
    if (fs.existsSync(seed)) fs.copyFileSync(seed, live);
  }
  // harvest.json holds the operator tokens; carry it over on first packaged run
  // so the account list is not empty on a fresh install.
  const harvest = path.join(home, "harvest.json");
  if (app.isPackaged && !fs.existsSync(harvest)) {
    const seed = path.join(process.resourcesPath, "seed", "harvest.json");
    if (fs.existsSync(seed)) fs.copyFileSync(seed, harvest);
  }
  // The config names media by filename, and the engine looks for those beside
  // the config. A fresh install had an empty media folder, so every attachment
  // was silently dropped. Seed the shipped files, never overwrite a file the
  // operator already has under that name.
  fs.mkdirSync(path.join(home, "media"), { recursive: true });
  const mediaSeed = app.isPackaged
    ? path.join(process.resourcesPath, "seed", "media")
    : path.join(__dirname, "..", "..", "NukeBotConfig", "media");
  if (fs.existsSync(mediaSeed)) {
    for (const name of fs.readdirSync(mediaSeed)) {
      const from = path.join(mediaSeed, name);
      const to = path.join(home, "media", name);
      try {
        if (fs.statSync(from).isFile() && !fs.existsSync(to)) fs.copyFileSync(from, to);
      } catch {
        // one unreadable file must not stop the app from opening
      }
    }
  }
  fs.mkdirSync(path.join(home, "cache"), { recursive: true });
  return live;
}

function resolveServer() {
  const runtime = path.join(process.resourcesPath || "", "runtime", "python.exe");
  if (app.isPackaged && fs.existsSync(runtime)) {
    return {
      cmd: runtime,
      args: ["-u", path.join(process.resourcesPath, "server", "app.py"), "--port", "0"],
      cwd: process.resourcesPath,
    };
  }
  // Dev: run the module straight from the repo so a backend edit is a reload.
  const script = path.resolve(__dirname, "..", "server", "app.py");
  const python = process.env.NUKECORD_PYTHON || "python";
  return { cmd: python, args: ["-u", script, "--port", "0"], cwd: path.resolve(__dirname, "..", "..") };
}

function startBackend() {
  return new Promise((resolve, reject) => {
    const { cmd, args, cwd } = resolveServer();
    const configPath = ensureConfig();
    backend = spawn(cmd, args, {
      cwd,
      env: {
        ...process.env,
        PYTHONIOENCODING: "utf-8",
        PYTHONUNBUFFERED: "1",
        PYTHONNOUSERSITE: "1",
        NUKECORD_ROOT: app.isPackaged ? process.resourcesPath : cwd,
        // The panel prints this in the top bar. The packaged server cannot read
        // package.json — it lives in the asar, not in resources — so the shell
        // that owns the build number hands it over.
        NUKECORD_VERSION: app.getVersion(),
        NUKECORD_DATA: path.dirname(configPath),
        NUKECORD_CONF: path.dirname(configPath),
        CONFIG_PATH: configPath,
        // The engine watches this pid and exits when it is gone, so a panel
        // that dies hard cannot leave a backend - and a run - behind.
        NUKECORD_PANEL_PID: String(process.pid),
      },
      windowsHide: true,
    });

    let settled = false;
    // The port line is a few bytes and a pipe hands over whatever arrived.
    // Matching each chunk on its own meant a split `NUKECORD_PORT=5` / `1234`
    // was never seen, and the shell sat there until the 30 s timeout told the
    // operator the backend had failed when it was serving fine.
    let tail = "";
    const timer = setTimeout(() => {
      if (!settled) { settled = true; reject(new Error("backend did not report a port in 30s")); }
    }, 30000);

    backend.stdout.on("data", (chunk) => {
      const text = chunk.toString();
      process.stdout.write(text);
      tail = (tail + text).slice(-256);
      const match = /NUKECORD_PORT=(\d+)/.exec(tail);
      if (match && !settled) {
        settled = true;
        clearTimeout(timer);
        resolve(Number(match[1]));
      }
    });

    backend.stderr.on("data", (chunk) => process.stderr.write(chunk.toString()));

    backend.on("exit", (code) => {
      backend = null;
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`backend exited with code ${code} before binding`));
      } else if (!shuttingDown) {
        dialog.showErrorBox("Backend stopped", `The engine exited with code ${code}. Restart the app.`);
        app.quit();
      }
    });

    backend.on("error", (err) => {
      if (!settled) { settled = true; clearTimeout(timer); reject(err); }
    });
  });
}

function createWindow(port) {
  window = new BrowserWindow({
    width: 1180,
    height: 780,
    minWidth: 940,
    minHeight: 620,
    backgroundColor: "#000000",
    show: false,
    title: "Nukecord",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });

  window.once("ready-to-show", () => {
    window.maximize();
    window.show();
  });
  window.loadURL(`http://127.0.0.1:${port}/`);

  // External links go to the real browser, never into the shell - and only
  // http(s) ones. `shell.openExternal` hands the string to the OS, so a link
  // written as `file:///C:/Windows/System32/calc.exe` or a custom protocol
  // registered by something else would have launched a program from the panel.
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });

  // The window shows the engine. A link without target=_blank would navigate
  // the whole panel off 127.0.0.1 and leave a page with no engine behind it.
  window.webContents.on("will-navigate", (event, url) => {
    let sameOrigin = false;
    try {
      sameOrigin = new URL(url).origin === `http://127.0.0.1:${port}`;
    } catch {
      sameOrigin = false;
    }
    if (sameOrigin) return;
    event.preventDefault();
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
  });
}

function killBackend() {
  if (!backend) return;
  const pid = backend.pid;
  backend = null;
  try {
    execFile("taskkill", ["/T", "/F", "/PID", String(pid)], () => {});
  } catch {
    /* already gone */
  }
}

app.whenReady().then(async () => {
  if (!ownsProfile) return;
  try {
    const port = await startBackend();
    createWindow(port);
  } catch (err) {
    dialog.showErrorBox("Nukecord could not start", String(err.message || err));
    app.quit();
  }
});

app.on("window-all-closed", () => {
  shuttingDown = true;
  killBackend();
  app.quit();
});

app.on("before-quit", () => {
  shuttingDown = true;
  killBackend();
});

process.on("exit", killBackend);
