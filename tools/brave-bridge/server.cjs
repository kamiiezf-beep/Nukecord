#!/usr/bin/env node
/**
 * brave-bridge — the missing half of the opencode browser extension.
 *
 * The `opencode` extension (MV3, id hfcbhcdkcgednmoabhfmpahdfcfdajea) is a thin
 * CDP relay that connects out to a local bridge and executes browser actions
 * against the operator's real Brave profile. The published tooling that would
 * host that bridge was never shipped, so this server implements the protocol
 * the extension expects:
 *
 *   GET  /                       reachability probe (fetch mode:no-cors)
 *   POST /pair                   body empty -> local trust, returns {token}
 *                                body = 8-char code -> validates a pending code
 *   POST /credentials?token=..   returns {apiBase, password, browserContext}
 *   GET  /api/info               Basic auth metadata for the panel
 *   POST /update                 panel self-update probe, answers "no update"
 *   WS   /bridge?role=extension&token=..
 *                                the extension's command channel
 *
 * Control surface used by the bench driver:
 *
 *   POST /exec    {action, params, sessionId?, timeoutMs?} -> {ok, result}
 *   GET  /status  connection state, pending calls, counters
 *   GET  /log     bounded action log, newest last
 *
 * Wire format on the extension channel is {id, action, params, sessionId} in
 * and {id, ok, result} or {id, ok:false, error} out, exactly as the extension's
 * onmessage handler dispatches it.
 *
 *   node tools/brave-bridge/server.cjs [--port 4517] [--code ABCD1234]
 */
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { URL } = require("node:url");
const ws = require("./ws.cjs");

const DEFAULTS = {
  // The extension probes these in order and pairs with the first that answers.
  port: 4517,
  host: "127.0.0.1",
  apiBase: "http://127.0.0.1:4096",
  logLimit: 500,
  execTimeoutMs: 60_000,
  statePath: path.join(process.env.LOCALAPPDATA || process.env.TEMP || ".", "opencode-bridge", "state.json"),
};

function parseArgs(argv) {
  const out = { ...DEFAULTS };
  for (let i = 2; i < argv.length; i++) {
    const arg = argv[i];
    const next = () => argv[++i];
    if (arg === "--port") out.port = Number(next());
    else if (arg === "--host") out.host = next();
    else if (arg === "--code") out.code = String(next()).toUpperCase();
    else if (arg === "--api-base") out.apiBase = next();
    else if (arg === "--state") out.statePath = next();
    else if (arg === "--verbose" || arg === "-v") out.verbose = true;
    else if (arg === "--help" || arg === "-h") {
      console.log("usage: server.cjs [--port 4517] [--code ABCD1234] [--api-base URL] [--verbose]");
      process.exit(0);
    }
  }
  return out;
}

const config = parseArgs(process.argv);

// ------------------------------------------------------------------ state
// The token must survive restarts or the extension's stored credential goes
// stale and it silently stops reconnecting.
function loadState() {
  try {
    const raw = JSON.parse(fs.readFileSync(config.statePath, "utf8"));
    if (typeof raw.token === "string" && /^[a-f0-9]{64}$/.test(raw.token)) return raw;
  } catch {
    // first run, or a corrupt file we simply replace
  }
  return null;
}

function saveState(state) {
  fs.mkdirSync(path.dirname(config.statePath), { recursive: true });
  const tmp = `${config.statePath}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(state, null, 2), "utf8");
  fs.renameSync(tmp, config.statePath);
}

const persisted = loadState();
const state = {
  token: persisted ? persisted.token : crypto.randomBytes(32).toString("hex"),
  clientId: persisted && persisted.clientId ? persisted.clientId : crypto.randomUUID(),
  createdAt: persisted && persisted.createdAt ? persisted.createdAt : new Date().toISOString(),
};
saveState(state);

// A pending pairing code is single-use and short lived; `--code` pins one so a
// human can type it into the side panel without racing the clock.
let pendingCode = config.code || null;
let pendingCodeAt = config.code ? Date.now() : 0;
const CODE_TTL_MS = 10 * 60_000;

function issueCode() {
  const alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
  let code = "";
  for (let i = 0; i < 8; i++) code += alphabet[crypto.randomInt(alphabet.length)];
  pendingCode = code;
  pendingCodeAt = Date.now();
  return code;
}

// ------------------------------------------------------------------ logging
const logEntries = [];
let logSeq = 0;

function log(entry) {
  logSeq++;
  const record = { n: logSeq, at: new Date().toISOString(), ...entry };
  logEntries.push(record);
  if (logEntries.length > config.logLimit) logEntries.splice(0, logEntries.length - config.logLimit);
  if (config.verbose) {
    const detail = record.detail ? ` ${record.detail}` : "";
    console.log(`[${record.at}] ${record.kind.padEnd(9)} ${record.action || ""}${detail}`);
  }
  return record;
}

// ------------------------------------------------------------------ channels
let channel = null; // the live extension WebSocket
let channelSince = null;
const pending = new Map(); // call id -> {resolve, reject, timer, action}
const counters = { connected: 0, disconnected: 0, exec: 0, failed: 0 };

function send(id, action, params, sessionId) {
  if (!channel || !channel.open) throw new Error("extension not connected");
  const frame = { id, action, params: params || {} };
  if (sessionId) frame.sessionId = sessionId;
  const text = JSON.stringify(frame);
  if (Buffer.byteLength(text) > 1 << 20) throw new Error("payload exceeds the extension's 1 MB limit");
  const written = channel.send(text);
  if (config.verbose) {
    log({ kind: "frame", action: "out", detail: `${text.length}B write=${written} ${text.slice(0, 100)}` });
  }
}

function exec(action, params = {}, options = {}) {
  return new Promise((resolve, reject) => {
    if (!channel || !channel.open) {
      reject(new Error("extension not connected"));
      return;
    }
    const id = options.id || crypto.randomUUID();
    const timeoutMs = Number(options.timeoutMs) || config.execTimeoutMs;
    const timer = setTimeout(() => {
      pending.delete(id);
      // The extension aborts on a cancel frame, so a timeout also frees its side.
      try {
        if (channel && channel.open) channel.send(JSON.stringify({ type: "cancel", id }));
      } catch {
        // channel died while we were timing out
      }
      reject(new Error(`action ${action} timed out after ${timeoutMs}ms`));
    }, timeoutMs);
    pending.set(id, { resolve, reject, timer, action });
    counters.exec++;
    try {
      send(id, action, params, options.sessionId);
    } catch (error) {
      clearTimeout(timer);
      pending.delete(id);
      counters.failed++;
      reject(error);
    }
  });
}

function settle(id, ok, payload) {
  const call = pending.get(id);
  if (!call) return;
  pending.delete(id);
  clearTimeout(call.timer);
  if (ok) call.resolve(payload);
  else {
    counters.failed++;
    call.reject(new Error(String(payload)));
  }
}

// ------------------------------------------------------------------ http
const JSON_HEADERS = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" };

// Every control the driver supports, so a sweep can prove each action against
// markup it owns instead of hoping a third-party page has a <select>.
const TEST_PAGE = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>bridge test page</title>
<style>
  body { font: 15px/1.5 system-ui, sans-serif; margin: 32px; max-width: 720px; }
  label { display: block; margin: 12px 0 4px; font-weight: 600; }
  input, textarea, select, button { font: inherit; padding: 6px 8px; }
  #hoverbox { display: inline-block; margin-top: 12px; padding: 14px 22px; border: 2px dashed #888; border-radius: 8px; }
  #hoverbox.hot { border-color: #e33; background: #fee; }
  #drop { margin-top: 12px; padding: 26px; border: 2px solid #888; border-radius: 8px; min-height: 20px; }
  #drop.over { background: #efe; }
  #out { margin-top: 18px; padding: 10px; background: #f4f4f4; border-radius: 6px; white-space: pre-wrap; }
  #late { display: none; }
</style></head><body>
<h1>Bridge test page</h1>
<form id="f" action="/echo" method="post">
  <label for="name">Full name</label>
  <input id="name" name="name" placeholder="Jane Doe" autocomplete="off">
  <label for="email">Email</label>
  <input id="email" name="email" type="email" placeholder="jane@example.com">
  <label for="notes">Notes</label>
  <textarea id="notes" name="notes" rows="3" placeholder="anything"></textarea>
  <label for="size">Size</label>
  <select id="size" name="size">
    <option value="s">Small</option>
    <option value="m" selected>Medium</option>
    <option value="l">Large</option>
  </select>
  <label><input id="agree" name="agree" type="checkbox"> I agree</label>
  <label><input id="plan-pro" name="plan" type="radio" value="pro"> Pro plan</label>
  <label><input id="plan-free" name="plan" type="radio" value="free"> Free plan</label>
  <label for="avatar">Avatar</label>
  <input id="avatar" name="avatar" type="file">
  <button id="go" type="submit">Send</button>
  <button id="alert" type="button">Alert</button>
  <button id="prompt" type="button">Prompt</button>
</form>
<div id="hoverbox">hover me</div>
<div id="drop">drop zone</div>
<div id="dragme" draggable="true">drag me</div>
<div id="out">idle</div>
<div id="late">appeared late</div>
<script>
  const out = document.getElementById("out");
  const box = document.getElementById("hoverbox");
  box.addEventListener("mouseenter", () => { box.classList.add("hot"); box.dataset.hovered = "1"; });
  box.addEventListener("mouseleave", () => { box.classList.remove("hot"); box.dataset.hovered = "0"; });
  const drop = document.getElementById("drop");
  const dragme = document.getElementById("dragme");
  // A real drag source puts the payload on the dataTransfer; without this the
  // drop handler has nothing to read even when the interception is correct.
  dragme.addEventListener("dragstart", (e) => {
    e.dataTransfer.setData("text/plain", dragme.textContent.trim());
    e.dataTransfer.effectAllowed = "copy";
  });
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); drop.textContent = "dropped: " + (e.dataTransfer ? e.dataTransfer.getData("text/plain") : ""); });
  document.getElementById("alert").addEventListener("click", () => alert("hello from the test page"));
  document.getElementById("prompt").addEventListener("click", () => { const v = prompt("type something", "default"); out.textContent = "prompt: " + v; });
  setTimeout(() => { document.getElementById("late").style.display = "block"; }, 1500);
</script>
</body></html>`;

function sendJson(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, { ...JSON_HEADERS, "content-length": Buffer.byteLength(text) });
  res.end(text);
}

function readBody(req, limit = 1 << 20) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > limit) {
        reject(new Error("body too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function sameToken(candidate) {
  if (typeof candidate !== "string" || candidate.length !== state.token.length) return false;
  try {
    return crypto.timingSafeEqual(Buffer.from(candidate), Buffer.from(state.token));
  } catch {
    return false;
  }
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || `${config.host}:${config.port}`}`);
  const route = url.pathname;

  try {
    if (req.method === "GET" && route === "/") {
      res.writeHead(200, { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" });
      res.end("opencode bridge\n");
      return;
    }

    if (req.method === "GET" && route === "/test") {
      // Self-hosted control surface for exercising every driver action against
      // known markup: text, textarea, select, checkbox, radio, file, hover,
      // drag, dialog and a form that echoes what was submitted.
      const html = TEST_PAGE;
      res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
      res.end(html);
      return;
    }

    if (req.method === "POST" && route === "/echo") {
      const body = await readBody(req);
      sendJson(res, 200, { ok: true, received: body, at: new Date().toISOString() });
      return;
    }

    if (req.method === "GET" && route === "/health") {
      sendJson(res, 200, {
        ok: true,
        connected: Boolean(channel && channel.open),
        since: channelSince,
        port: config.port,
        counters,
      });
      return;
    }

    if (req.method === "POST" && route === "/pair") {
      const body = (await readBody(req)).trim();
      const auth = req.headers.authorization || "";
      // Two shapes arrive here: the local panel posts an empty body and trusts
      // loopback, and the pairing UI posts an 8-char code as text/plain.
      if (!body) {
        log({ kind: "pair", action: "local", detail: "empty body accepted" });
        sendJson(res, 200, { token: state.token, clientId: state.clientId, apiBase: config.apiBase });
        return;
      }
      const code = body.toUpperCase();
      if (auth.startsWith("Basic ")) {
        try {
          const decoded = Buffer.from(auth.slice(6), "base64").toString("utf8");
          if (!decoded.startsWith("opencode:")) throw new Error("bad principal");
        } catch {
          log({ kind: "pair", action: "reject", detail: "malformed basic auth" });
          sendJson(res, 401, { error: "bad authorization" });
          return;
        }
      }
      const expired = pendingCode && Date.now() - pendingCodeAt > CODE_TTL_MS;
      if (expired) pendingCode = null;
      if (!pendingCode || code !== pendingCode) {
        log({ kind: "pair", action: "reject", detail: expired ? "code expired" : "code mismatch" });
        sendJson(res, 401, { error: "codigo invalido" });
        return;
      }
      pendingCode = null; // single use
      log({ kind: "pair", action: "code", detail: "paired with code" });
      sendJson(res, 200, { token: state.token, clientId: state.clientId, apiBase: config.apiBase });
      return;
    }

    if (req.method === "POST" && route === "/credentials") {
      const token = url.searchParams.get("token") || "";
      if (!sameToken(token)) {
        sendJson(res, 401, { error: "bad token" });
        return;
      }
      // apiBase stays on the panel's default so nothing rewrites its config;
      // browserContext only feeds the panel's workspace label.
      sendJson(res, 200, {
        apiBase: config.apiBase,
        browserContext: { directory: process.cwd() },
      });
      return;
    }

    if (req.method === "GET" && route === "/api/info") {
      sendJson(res, 200, { name: "opencode", version: "1.4.28", bridge: true, apiBase: config.apiBase });
      return;
    }

    if (req.method === "POST" && route === "/update") {
      sendJson(res, 200, { ok: true, updated: false, version: "1.4.28" });
      return;
    }

    if (req.method === "POST" && route === "/exec") {
      const raw = await readBody(req);
      let body;
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        sendJson(res, 400, { ok: false, error: "body must be JSON" });
        return;
      }
      if (typeof body.action !== "string" || !body.action) {
        sendJson(res, 400, { ok: false, error: "action is required" });
        return;
      }
      const started = Date.now();
      try {
        const result = await exec(body.action, body.params || {}, {
          sessionId: body.sessionId,
          timeoutMs: body.timeoutMs,
          id: body.id,
        });
        const elapsed = Date.now() - started;
        log({ kind: "exec", action: body.action, detail: `${elapsed}ms ok` });
        sendJson(res, 200, { ok: true, result, elapsed });
      } catch (error) {
        const elapsed = Date.now() - started;
        log({ kind: "exec", action: body.action, detail: `${elapsed}ms ${String(error.message || error)}` });
        sendJson(res, 200, { ok: false, error: String(error.message || error), elapsed });
      }
      return;
    }

    if (req.method === "GET" && route === "/status") {
      sendJson(res, 200, {
        ok: true,
        connected: Boolean(channel && channel.open),
        since: channelSince,
        pending: pending.size,
        counters,
        tokenPrefix: state.token.slice(0, 8),
        port: config.port,
        code: pendingCode,
        codeExpiresIn: pendingCode ? Math.max(0, CODE_TTL_MS - (Date.now() - pendingCodeAt)) : null,
      });
      return;
    }

    if (req.method === "GET" && route === "/log") {
      const since = Number(url.searchParams.get("since") || 0);
      const entries = logEntries.filter((entry) => entry.n > since);
      sendJson(res, 200, { ok: true, entries, last: logSeq });
      return;
    }

    sendJson(res, 404, { error: "not found", route });
  } catch (error) {
    sendJson(res, 500, { error: String(error && error.message ? error.message : error) });
  }
});

server.on("upgrade", (req, socket, head) => {
  const url = new URL(req.url, `http://${req.headers.host || `${config.host}:${config.port}`}`);
  if (url.pathname !== "/bridge") {
    socket.destroy();
    return;
  }
  const role = url.searchParams.get("role");
  const token = url.searchParams.get("token") || "";
  if (role !== "extension" || !sameToken(token)) {
    log({ kind: "bridge", action: "reject", detail: `role=${role}` });
    socket.destroy();
    return;
  }

  const live = ws.accept(req, socket, head);
  if (!live) return;

  // One extension channel at a time; a reconnect replaces the old socket.
  if (channel && channel.open) {
    log({ kind: "bridge", action: "replace", detail: "new connection superseded old" });
    channel.close(1000, "superseded");
  }
  channel = live;
  channelSince = new Date().toISOString();
  counters.connected++;
  log({ kind: "bridge", action: "open", detail: `role=${role}` });

  // A half-open socket looks identical to a healthy one from our side, so probe
  // it once on connect: a live client answers a ping with a pong.
  live.on("pong", () => {
    if (config.verbose) log({ kind: "frame", action: "pong", detail: "alive" });
  });
  live.ping();

  live.on("message", (text) => {
    let message;
    try {
      message = JSON.parse(text);
    } catch {
      log({ kind: "bridge", action: "bad-frame", detail: "not JSON" });
      return;
    }
    if (config.verbose) {
      // Frames are tiny; the head is enough to tell a reply from a hello.
      log({ kind: "frame", action: "in", detail: `${text.length}B ${text.slice(0, 120)}` });
    }
    if (message && message.id && Object.prototype.hasOwnProperty.call(message, "ok")) {
      settle(message.id, Boolean(message.ok), message.ok ? message.result : message.error);
    }
  });

  live.on("close", () => {
    if (channel === live) {
      channel = null;
      channelSince = null;
      counters.disconnected++;
      log({ kind: "bridge", action: "close" });
    }
    // Anything still in flight can never land; fail it now rather than at timeout.
    for (const [id, call] of pending) {
      clearTimeout(call.timer);
      call.reject(new Error("bridge disconnected"));
      pending.delete(id);
    }
  });
});

server.listen(config.port, config.host, () => {
  const code = config.code ? config.code : issueCode();
  console.log(`brave-bridge listening on http://${config.host}:${config.port}`);
  console.log(`token   ${state.token.slice(0, 12)}… (${state.token.length} hex chars)`);
  console.log(`pairing code  ${code}   (expires in ${Math.round(CODE_TTL_MS / 60000)} min, single use)`);
  console.log(`waiting for the opencode extension to connect…`);
  log({ kind: "server", action: "listen", detail: `${config.host}:${config.port}` });
});

const shutdown = () => {
  log({ kind: "server", action: "stop" });
  if (channel && channel.open) channel.close(1001, "shutting down");
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 1500).unref();
};
process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
