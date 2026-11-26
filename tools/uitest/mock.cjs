#!/usr/bin/env node
/**
 * mock — a stand-in for web/server/app.py, so the UI can be driven without an
 * engine, a Discord token, or a child process.
 *
 * It serves the real files out of web/ui and answers every route app.js calls
 * from a captured fixture (tools/uitest/state.json). Writes are recorded in
 * order and exposed on GET /api/_rec, which is how the test asserts what the
 * page actually sent — the request body, not the intent behind it.
 *
 * The clamp table is duplicated from web/server/app.py on purpose: if the two
 * ever drift, the UI test fails, which is the point.
 *
 *   node tools/uitest/mock.cjs            # listens on an ephemeral port
 *   node tools/uitest/mock.cjs --port 4521
 */
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");

const UI = path.join(__dirname, "..", "..", "web", "ui");
const FIXTURE = path.join(__dirname, "state.json");

const COUNT_SPEC = {
  channels: [250, 1, 500],
  messages_per_channel: [10, 1, 100],
  channel_concurrency: [16, 1, 40],
};

function clampCount(key, value) {
  const [, low, high] = COUNT_SPEC[key];
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  return Math.max(low, Math.min(Math.trunc(n), high));
}

/* --------------------------------------------------------------- recording */
let recorded = [];
let seq = 0;
function record(route, body) {
  const entry = { n: ++seq, route, body, at: Date.now() };
  recorded.push(entry);
  return entry;
}

/* ------------------------------------------------------------------ helpers */
const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
};

function sendJson(res, code, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(code, {
    "Content-Type": "application/json",
    "Content-Length": Buffer.byteLength(body),
    "Cache-Control": "no-store",
  });
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve) => {
    let raw = "";
    req.on("data", (chunk) => { raw += chunk; });
    req.on("end", () => {
      if (!raw) return resolve({});
      try { resolve(JSON.parse(raw)); } catch { resolve({ __unparsed: raw }); }
    });
  });
}

function serveStatic(res, file) {
  const target = path.join(UI, file);
  // The only directory the server knows about; a traversal attempt is a 404.
  if (!target.startsWith(UI)) return sendJson(res, 403, { ok: false, error: "outside ui" });
  fs.readFile(target, (error, data) => {
    if (error) return sendJson(res, 404, { ok: false, error: "not found" });
    res.writeHead(200, {
      "Content-Type": MIME[path.extname(target)] || "application/octet-stream",
      "Content-Length": data.length,
      "Cache-Control": "no-store",
    });
    res.end(data);
  });
}

/* ------------------------------------------------------------------- routes */
async function route(req, res) {
  const url = new URL(req.url, "http://127.0.0.1");
  // A caller that joined two base URLs ("//api/state") must still land here.
  const routePath = url.pathname.replace(/\/{2,}/g, "/");

  if (routePath === "/api/state") {
    const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
    return sendJson(res, 200, state);
  }

  if (routePath === "/api/health") return sendJson(res, 200, { ok: true, pid: process.pid, version: 1 });

  if (routePath === "/api/stream") {
    // EventSource. The page only needs the connection to open; the fixture is
    // the state, and no test here depends on a pushed frame.
    res.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      Connection: "keep-alive",
    });
    res.write(": ready\n\n");
    const beat = setInterval(() => res.write(": tick\n\n"), 20000);
    req.on("close", () => clearInterval(beat));
    return undefined;
  }

  if (routePath === "/api/_rec" && req.method === "GET") {
    return sendJson(res, 200, { ok: true, rows: recorded });
  }
  if (routePath === "/api/_reset" && req.method === "POST") {
    recorded = [];
    seq = 0;
    return sendJson(res, 200, { ok: true });
  }

  if (req.method === "POST") {
    const body = await readBody(req);

    if (routePath === "/api/settings") {
      record(routePath, body);
      const omega = {};
      for (const key of Object.keys(COUNT_SPEC)) {
        if (!(key in body)) continue;
        const got = clampCount(key, body[key]);
        if (got === null) continue;
        omega[key] = got;
      }
      if (Array.isArray(body.phases)) omega.phases = body.phases;
      return sendJson(res, 200, { ok: true, omega });
    }

    if (routePath === "/api/nuke") {
      record(routePath, body);
      return sendJson(res, 200, { ok: true, pid: 4242 });
    }

    if (routePath === "/api/verify_all") {
      record(routePath, body);
      const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
      const ids = Array.isArray(body.guilds) && body.guilds.length
        ? body.guilds.map(String)
        : state.guilds.map((g) => g.id);
      const by_guild = { ...((state.verify && state.verify.by_guild) || {}) };
      const results = ids.map((id) => {
        const row = state.guilds.find((g) => g.id === id) || state.guilds[0];
        const channels = state.omega.channels;
        const line = `${row.name} · ${channels} channels · 8 roles · ${channels - 2} topics · ok`;
        by_guild[id] = { ok: true, at: Date.now() / 1000, line, channels };
        return { guild: id, ok: true, line };
      });
      return sendJson(res, 200, {
        ok: true,
        results,
        line: `${results.length}/${results.length} servers read back · all ok`,
        by_guild,
      });
    }

    if (routePath === "/api/verify") {
      record(routePath, body);
      const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
      const guild = String(body.guild || state.guilds[0].id);
      const row = state.guilds.find((g) => g.id === guild) || state.guilds[0];
      const wanted = clampCount("channels", body.expect_channels);
      // A report shaped exactly like tools/verify.py's --json output.
      const facts = {
        id: row.id, name: row.name, channels: wanted ?? state.omega.channels,
        text_channels: (wanted ?? state.omega.channels) - 2, roles: 8,
        topics: (wanted ?? state.omega.channels) - 2, icon: true, description: "",
      };
      const verify = {
        guild, bot: "bot1", bot_key: "b1", facts,
        messages: { sampled_messages: 40, sampled_pings: 37 },
        problems: [], ok: true,
      };
      const line = `${facts.name} · ${facts.channels} channels · ${facts.roles} roles · ${facts.topics} topics · ok`;
      // The badge map the real backend returns: one entry per guild that has
      // been read back, so the card can answer without a second request.
      const by_guild = { ...((state.verify && state.verify.by_guild) || {}) };
      by_guild[guild] = {
        ok: true,
        at: Date.now() / 1000,
        line,
        channels: facts.channels,
      };
      return sendJson(res, 200, { ok: true, verify, line, by_guild });
    }

    if (routePath === "/api/autopilot" || routePath === "/api/stop") {
      record(routePath, body);
      return sendJson(res, 200, { ok: true, note: "nothing running" });
    }

    if (routePath === "/api/supervisor") {
      record(routePath, body);
      const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
      const supervisor = { ...state.supervisor };
      if (body.action === "arm" || body.action === "disarm") supervisor.enabled = body.action === "arm";
      return sendJson(res, 200, { ok: true, supervisor });
    }

    if (routePath === "/api/panel") {
      record(routePath, body);
      const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
      return sendJson(res, 200, { ok: true, panel: { ...state.panel, ...body } });
    }

    if (routePath === "/api/spec") {
      record(routePath, body);
      const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
      const bots = state.panel.selected;
      const channels = clampCount("channels", 120);
      const messages = clampCount("messages_per_channel", 6);
      return sendJson(res, 200, {
        ok: true,
        spec: {
          intent: "nuke",
          guild: state.guilds[0].id,
          all: false,
          bots,
          bot_count: bots.length,
          channels,
          messages,
          cycles: 0,
          interval: 120,
          preset: "config",
          phases: state.omega.phases,
          summary: `one pass against ${state.guilds[0].name} with ${bots.length} bot(s) · `
            + `${channels} channels × ${messages} msg = ${bots.length * channels * messages} pings`,
          next_move: "send it, then read the pings line in the log",
          per_cycle: bots.length * channels * messages,
          text: body.text,
        },
      });
    }

    if (routePath === "/api/tokens") {
      record(routePath, body);
      return sendJson(res, 200, { ok: true, label: "pasted" });
    }

    return sendJson(res, 404, { ok: false, error: "no route " + routePath });
  }

  if (routePath === "/api/log/export") {
    // Same shape as api_log_export: a plain-text attachment.
    const body = "2026-01-01 00:00:00  good  [NUKE] exited code=0\n";
    res.writeHead(200, {
      "Content-Type": "text/plain; charset=utf-8",
      "Content-Length": Buffer.byteLength(body),
      "Content-Disposition": 'attachment; filename="nukecord-test.log"',
      "Cache-Control": "no-store",
    });
    res.end(body);
    return undefined;
  }

  if (routePath === "/api/log") return sendJson(res, 200, { ok: true, rows: [], seq: 0 });
  if (routePath === "/api/metrics") return sendJson(res, 200, { ok: true, metrics: {} });

  if (routePath === "/" || routePath === "/index.html") return serveStatic(res, "index.html");
  return serveStatic(res, routePath.replace(/^\/+/, ""));
}

function start(port = 0) {
  const server = http.createServer((req, res) => {
    route(req, res).catch((error) => {
      sendJson(res, 500, { ok: false, error: String(error && error.message) });
    });
  });
  return new Promise((resolve) => {
    server.listen(port, "127.0.0.1", () => {
      const address = server.address();
      resolve({ server, port: address.port, url: `http://127.0.0.1:${address.port}/` });
    });
  });
}

module.exports = { start };

if (require.main === module) {
  const at = process.argv.indexOf("--port");
  const port = at >= 0 ? Number(process.argv[at + 1]) : 0;
  start(port).then(({ url }) => {
    console.log(`mock listening on ${url}`);
    console.log("ctrl-c to stop");
  });
}
