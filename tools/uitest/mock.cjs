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
// Mirrors tools/modules.py. The names are load-bearing: the panel test asserts
// every original module reaches the DOM under the name it shipped with, so a
// rename here is a failing test, not a silent drift.
const MODULES = [
  { key: "nuke", name: "Nuke", tag: "NUKE", group: "rebuild",
    summary: "Wipe and rebuild one server: channels, name, icon, then flood.",
    detail: "Deletes every channel and thread it can, rebuilds the channel budget.",
    fields: [], phases: false, bounded: true, per_bot: true },
  { key: "super_nuke", name: "Super Nuke", tag: "SUPER NUKE", group: "rebuild",
    summary: "Multi-bot channel saturation — the whole fleet builds one range of channels.",
    detail: "Splits the channel budget across every bot you picked.",
    fields: [
      { key: "channels", label: "channels", env: "SN_CHANNELS", kind: "int", default: 250, min: 1, max: 500, help: "Total across the fleet." },
      { key: "seconds", label: "flood for", env: "SN_SECONDS", kind: "int", default: 60, min: 0, max: 3600, unit: "s", help: "0 means until you press Stop." },
    ], phases: false, bounded: false, per_bot: true },
  { key: "loop", name: "Loop", tag: "LOOP MODE", group: "rebuild",
    summary: "The original endless rebuild loop — delete, create, flood, sleep, again.",
    detail: "One cycle deletes, creates up to 50 channels and floods them, then repeats.",
    fields: [{ key: "cycles", label: "cycles", env: "LOOP_CYCLES", kind: "int", default: 0, min: 0, max: 9999, help: "0 means forever." }],
    phases: false, bounded: false, per_bot: true },
  { key: "purge", name: "Total Purge", tag: "TOTAL PURGE", group: "destroy",
    summary: "Wipe, rebrand, ban wave, then lockdown that keeps the server dead.",
    detail: "Deletes every channel and thread, rewrites the identity, bans, then locks down.",
    fields: [{ key: "lockdown_cycles", label: "lockdown ticks", env: "LOCKDOWN_CYCLES", kind: "int", default: 0, min: 0, max: 9999, help: "0 means never stops." }],
    phases: false, bounded: false, per_bot: true },
  { key: "silent", name: "Silent Ban", tag: "SILENT BAN", group: "destroy",
    summary: "Mass ban with no channel noise — nobody sees a message.",
    detail: "Walks the full member list and bans everyone without administrator.",
    fields: [], phases: false, bounded: true, per_bot: true },
  { key: "chaos", name: "Chaos Mode", tag: "CHAOS MODE", group: "destroy",
    summary: "Gives every human member an all-permissions role.",
    detail: "Creates a role with every permission and grants it to every human.",
    fields: [], phases: false, bounded: true, per_bot: true },
  { key: "dm", name: "Mass DM", tag: "MASS DM", group: "reach",
    summary: "DMs every member from the DM pool, as an embed.",
    detail: "Reads the DM pool from Content and sends one embed per human member.",
    fields: [], phases: false, bounded: true, per_bot: true },
  { key: "webhook", name: "Webhook Spam", tag: "WEBHOOK SPAM", group: "reach",
    summary: "Creates a webhook per channel and floods through it.",
    detail: "One webhook identity per channel, posting the webhook message pool.",
    fields: [], phases: false, bounded: true, per_bot: true },
  { key: "clean", name: "Clean Exit", tag: "CLEAN EXIT", group: "reach",
    summary: "Burn the footprint: delete the server if the bot owns it, otherwise leave.",
    detail: "The last thing you run. Owned guilds are deleted; the rest are left.",
    fields: [], phases: false, bounded: true, per_bot: true },
  { key: "omega", name: "Omega", tag: "OMEGA", group: "pipeline",
    summary: "The full pipeline — every phase in order, with autonuke behind it.",
    detail: "Rebrand, invites, roles, emoji, purge, create, flood, webhooks, threads, ban, god, DM.",
    fields: [{ key: "oneshot", label: "one shot", env: "OMEGA_ONESHOT", kind: "bool", default: true, help: "On: run and exit." }],
    phases: true, bounded: true, per_bot: true },
];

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

function readRaw(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks)));
  });
}

/* ------------------------------------------------------------------- media */
// The real server keeps uploads on disk beside config.json; the mock keeps the
// same shape in memory so the chips, the pool count and the delete path all
// exercise the same UI code.
const MEDIA_EXTS = [".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif",
  ".mp4", ".mov", ".webm", ".mp3", ".ogg", ".wav"];
const CONTENT_LIMITS = { messages: 50, chars: 1900, media: 25, bytes: 8 * 1024 * 1024 };

function seedMedia() {
  const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
  const content = state.content || {};
  return {
    files: (content.files || []).map((file) => ({ ...file })),
    refs: (content.media || []).slice(),
    channel_messages: (content.channel_messages || []).slice(),
    webhook_messages: (content.webhook_messages || []).slice(),
    webhook_name: content.webhook_name || "",
    webhook_avatar: content.webhook_avatar || "",
    keep_branding: Boolean(content.keep_branding),
    attach_every: content.attach_every || 0,
    brand: {
      server_name: (content.brand && content.brand.server_name) || "",
      server_description: (content.brand && content.brand.server_description) || "",
      server_icon_path: (content.brand && content.brand.server_icon_path) || "",
      server_banner_path: (content.brand && content.brand.server_banner_path) || "",
      server_splash_path: (content.brand && content.brand.server_splash_path) || "",
    },
  };
}

let mediaState = seedMedia();

function contentBlock() {
  return {
    channel_messages: mediaState.channel_messages.slice(),
    webhook_messages: mediaState.webhook_messages.slice(),
    media: mediaState.refs.slice(),
    attach_every: mediaState.attach_every,
    webhook_name: mediaState.webhook_name,
    webhook_avatar: mediaState.webhook_avatar || "",
    keep_branding: Boolean(mediaState.keep_branding),
    brand: { ...mediaState.brand },
    files: mediaState.files.map((file) => ({ ...file })),
    limits: { ...CONTENT_LIMITS },
  };
}

function extOfPath(value) {
  const clean = String(value || "").split("?")[0].split("#")[0];
  const dot = clean.lastIndexOf(".");
  return dot < 0 ? "" : clean.slice(dot).toLowerCase();
}

function safeMediaName(name) {
  const base = String(name || "").split(/[\\/]/).pop();
  const cleaned = base.replace(/[^A-Za-z0-9._ -]+/g, "_").replace(/^[ .]+|[ .]+$/g, "");
  const dot = cleaned.lastIndexOf(".");
  if (!cleaned || dot < 0) return null;
  if (!MEDIA_EXTS.includes(cleaned.slice(dot).toLowerCase())) return null;
  return cleaned.slice(0, 100);
}

// A real 99-byte PNG, so /api/media/raw can answer with bytes a browser will
// actually decode the same way it decodes an upload.
const SAMPLE_PNG = path.join(__dirname, "fixtures", "sample.png");

function sendBytes(res, status, type, body) {
  res.writeHead(status, {
    "Content-Type": type,
    "Content-Length": body.length,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
  });
  res.end(body);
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

  if (routePath === "/api/health") return sendJson(res, 200, { ok: true, pid: process.pid, version: 1, app_version: "9.9.9-test" });

  if (routePath === "/api/modules") {
    const state = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));
    return sendJson(res, 200, {
      ok: true,
      modules: MODULES,
      bots: (state.bots || []).map((bot) => ({ key: bot.key, name: bot.name })),
      guilds: (state.guilds || []).map((guild) => ({
        id: guild.id,
        name: guild.name,
        bots: guild.bots || {},
        operator: guild.operator !== false,
      })),
      busy: false,
      run: state.run,
    });
  }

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
    mediaState = seedMedia();
    return sendJson(res, 200, { ok: true });
  }

  if (routePath === "/api/media" && req.method === "GET") {
    return sendJson(res, 200, { ok: true, files: mediaState.files, refs: mediaState.refs });
  }

  if (routePath === "/api/media/raw" && req.method === "GET") {
    const name = safeMediaName(url.searchParams.get("name") || "");
    record("/api/media/raw", { name });
    if (!name) return sendJson(res, 400, { ok: false, error: "not a media filename" });
    const known = mediaState.files.some((file) => file.name === name);
    if (!known) return sendJson(res, 404, { ok: false, error: "no such file" });
    return sendBytes(res, 200, "image/png", fs.readFileSync(SAMPLE_PNG));
  }

  if (routePath === "/api/media/fetch" && req.method === "POST") {
    const body = await readBody(req);
    record("/api/media/fetch", body);
    const urls = Array.isArray(body.urls) ? body.urls : [body.url];
    const stored = [];
    const failed = [];
    for (const raw of urls) {
      const ref = String(raw || "").trim();
      if (!/^https?:\/\//i.test(ref)) {
        failed.push({ url: ref, error: "not an http(s) URL" });
        continue;
      }
      const tail = ref.split("?")[0].split("#")[0].split("/").pop() || "grabbed";
      const name = safeMediaName(/\.[a-z0-9]{2,5}$/i.test(tail) ? tail : `${tail}.png`);
      if (!name) {
        failed.push({ url: ref, error: "not a media extension" });
        continue;
      }
      const size = 1234;
      mediaState.files = mediaState.files.filter((file) => file.name !== name);
      mediaState.files.push({ name, size });
      mediaState.files.sort((a, b) => a.name.localeCompare(b.name));
      stored.push({ name, size, url: ref });
    }
    return sendJson(res, stored.length ? 200 : 400, {
      ok: Boolean(stored.length),
      stored,
      failed,
      files: mediaState.files,
      error: stored.length ? "" : "nothing usable in those URLs",
    });
  }

  if (routePath === "/api/preview" && req.method === "POST") {
    const body = await readBody(req);
    record("/api/preview", body);
    const ref = mediaState.refs[0] || "";
    const attach = body.attach !== false && Boolean(ref);
    return sendJson(res, 200, {
      ok: true,
      guild: "Mock Guild",
      channel: "#general",
      message: "1",
      attachment: attach ? ref : "",
      // The failure mode that cost a live pass: an empty attachment with no
      // reason reads like the feature is broken.
      attachment_note: attach ? "" : (ref ? `${ref} could not be loaded — text only`
                                          : "no media in the pool — text only"),
      text: (mediaState.channel_messages[0] || "preview").replace("{i}", "1"),
    });
  }

  if (routePath === "/api/media" && req.method === "DELETE") {
    const name = safeMediaName(url.searchParams.get("name") || "");
    record("/api/media:delete", { name });
    if (!name) return sendJson(res, 400, { ok: false, error: "not a media filename" });
    const had = mediaState.files.some((file) => file.name === name);
    mediaState.files = mediaState.files.filter((file) => file.name !== name);
    // The real route removes the row only; the pool is a separate write, just
    // like the UI does it in two calls.
    return sendJson(res, had ? 200 : 404, had
      ? { ok: true, files: mediaState.files }
      : { ok: false, error: "no such file" });
  }

  if (routePath === "/api/media" && req.method === "POST") {
    const raw = await readRaw(req);
    const name = safeMediaName(url.searchParams.get("name") || "");
    record("/api/media", { name: url.searchParams.get("name") || "", bytes: raw.length });
    if (!name) {
      return sendJson(res, 400, {
        ok: false,
        error: "name must end in " + MEDIA_EXTS.slice().sort().join(", "),
      });
    }
    if (!raw.length) return sendJson(res, 400, { ok: false, error: "empty file" });
    if (raw.length > CONTENT_LIMITS.bytes) {
      return sendJson(res, 413, { ok: false, error: "file is over 8 MiB" });
    }
    mediaState.files = mediaState.files.filter((file) => file.name !== name);
    mediaState.files.push({ name, size: raw.length });
    mediaState.files.sort((a, b) => a.name.localeCompare(b.name));
    // The real server stores the file and the caller adds the ref; the mock
    // mirrors that so the UI still has to do the second write.
    return sendJson(res, 200, { ok: true, name, size: raw.length, files: mediaState.files });
  }

  if (routePath === "/api/brand" && req.method === "POST") {
    const body = await readBody(req);
    record("/api/brand", body);
    if (!body || !body.guild) {
      return sendJson(res, 400, { ok: false, error: "pick a server first" });
    }
    const brand = mediaState.brand;
    const sent = {};
    if (brand.server_name) sent.name = "landed";
    if (brand.server_description) sent.description = "landed";
    if (brand.server_icon_path) sent.icon = "landed";
    if (brand.server_banner_path) sent.banner = "dropped";
    if (brand.server_splash_path) sent.splash = "dropped";
    const landed = Object.keys(sent).filter((key) => sent[key] === "landed");
    const dropped = Object.keys(sent).filter((key) => sent[key] === "dropped");
    const parts = [];
    if (landed.length) parts.push(`${landed.join(" + ")} landed`);
    if (dropped.length) parts.push(`${dropped.join(" + ")} needs boosts`);
    return sendJson(res, 200, {
      ok: true,
      line: parts.join(" \u00b7 ") || "nothing applied",
      fields: sent,
      guild: { id: body.guild, name: brand.server_name, icon: "mock-hash",
        description: brand.server_description, banner: null, splash: null, premium_tier: 0 },
    });
  }

  if (routePath === "/api/brand" && req.method === "GET") {
    record("/api/brand", { pull: true, guild: url.searchParams.get("guild") || "" });
    return sendJson(res, 200, {
      ok: true,
      line: "pulled Mock Guild \u00b7 icon set",
      guild: { id: url.searchParams.get("guild") || "", name: "Mock Guild",
        description: "live about text", premium_tier: 0 },
      images: { icon: "mock-hash", banner: null, splash: null },
    });
  }

  if (routePath === "/api/settings/guild") {
    if (req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        line: "read only",
        fields: {},
        guild: { id: url.searchParams.get("guild") || "", name: "Mock Guild" },
        settings: { verification_level: 2, explicit_content_filter: 2,
          default_notifications: 1, afk_timeout: 300, preferred_locale: "en-US" },
      });
    }
    const body = await readBody(req);
    record(routePath, body);
    if (!body || !body.guild) {
      return sendJson(res, 400, { ok: false, error: "pick a server first" });
    }
    const wanted = body.settings || {};
    if (!Object.keys(wanted).length) {
      return sendJson(res, 400, { ok: false, error: "nothing to change" });
    }
    const sent = {};
    for (const key of Object.keys(wanted)) sent[key] = "landed";
    return sendJson(res, 200, {
      ok: true,
      line: `${Object.keys(sent).join(" + ")} landed`,
      fields: sent,
      guild: { id: body.guild, name: "Mock Guild" },
      settings: { verification_level: 3, explicit_content_filter: 2,
        default_notifications: 0, afk_timeout: 900, preferred_locale: "en-GB" },
    });
  }

  if (routePath === "/api/content" && req.method === "POST") {
    const body = await readBody(req);
    record(routePath, body);
    const saved = {};
    for (const key of ["channel_messages", "webhook_messages"]) {
      if (!(key in body)) continue;
      if (!Array.isArray(body[key])) {
        return sendJson(res, 400, { ok: false, error: `${key} must be a list of strings` });
      }
      const cleaned = body[key]
        .filter((item) => typeof item === "string")
        .map((item) => item.trim().slice(0, CONTENT_LIMITS.chars))
        .filter(Boolean)
        .slice(0, CONTENT_LIMITS.messages);
      mediaState[key] = cleaned;
      saved[key] = cleaned;
    }
    if ("media" in body) {
      if (!Array.isArray(body.media)) {
        return sendJson(res, 400, { ok: false, error: "media must be a list of URLs or filenames" });
      }
      const cleaned = [];
      for (const item of body.media) {
        if (typeof item !== "string") continue;
        const ref = item.trim().slice(0, 500);
        if (!ref || cleaned.includes(ref)) continue;
        cleaned.push(ref);
        if (cleaned.length >= CONTENT_LIMITS.media) break;
      }
      mediaState.refs = cleaned;
      saved.media = cleaned;
    }
    if ("webhook_name" in body) {
      mediaState.webhook_name = String(body.webhook_name || "").trim().slice(0, 80);
      saved.webhook_name = mediaState.webhook_name;
    }
    if ("webhook_avatar" in body) {
      const avatar = String(body.webhook_avatar || "").trim().slice(0, 400);
      if (avatar && !/^https?:\/\//.test(avatar)) {
        return sendJson(res, 400, {
          ok: false,
          error: "webhook_avatar must be an http(s) URL — Discord does not take a path",
        });
      }
      mediaState.webhook_avatar = avatar;
      saved.webhook_avatar = avatar;
    }
    if ("keep_branding" in body) {
      mediaState.keep_branding = Boolean(body.keep_branding);
      saved.keep_branding = mediaState.keep_branding;
    }
    if ("attach_every" in body) {
      const every = Number(body.attach_every);
      if (!Number.isFinite(every)) {
        return sendJson(res, 400, { ok: false, error: "attach_every must be a number 0-100" });
      }
      mediaState.attach_every = Math.max(0, Math.min(Math.trunc(every), 100));
      saved.attach_every = mediaState.attach_every;
    }
    if ("brand" in body) {
      if (!body.brand || typeof body.brand !== "object" || Array.isArray(body.brand)) {
        return sendJson(res, 400, { ok: false, error: "brand must be an object" });
      }
      for (const [key, limit] of [["server_name", 100], ["server_description", 300]]) {
        if (!(key in body.brand)) continue;
        mediaState.brand[key] = String(body.brand[key] || "").trim().slice(0, limit);
        saved[key] = mediaState.brand[key];
      }
      for (const key of ["server_icon_path", "server_banner_path", "server_splash_path"]) {
        if (!(key in body.brand)) continue;
        const value = String(body.brand[key] || "").trim().slice(0, 400);
        if (value && !MEDIA_EXTS.slice(0, 7).includes(extOfPath(value))) {
          return sendJson(res, 400, { ok: false, error: `${key} must be a png, jpg, gif or webp` });
        }
        mediaState.brand[key] = value;
        saved[key] = value;
      }
    }
    if (!Object.keys(saved).length) {
      return sendJson(res, 400, { ok: false, error: "nothing to save" });
    }
    return sendJson(res, 200, { ok: true, saved, content: contentBlock() });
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

    if (routePath === "/api/module") {
      record(routePath, body);
      const mod = MODULES.find((m) => m.key === body.module);
      if (!mod) return sendJson(res, 400, { ok: false, error: `unknown module ${body.module}` });
      if (!body.all && !body.guild) {
        return sendJson(res, 400, { ok: false, error: "pick a server, or pass all: true" });
      }
      return sendJson(res, 200, { ok: true, pid: 4343, module: mod.name });
    }

    if (routePath === "/api/bots") {
      record(routePath, body);
      const invite = "https://discord.com/oauth2/authorize?client_id=1506915163704393849"
        + "&scope=bot%20applications.commands&permissions=8";
      if (body.action === "add") {
        if (!String(body.token || "").trim()) {
          return sendJson(res, 400, { ok: false, error: "empty token" });
        }
        return sendJson(res, 200, {
          ok: true, name: "pasted bot", app_id: "1506915163704393849",
          invite, guilds: 2, manageable: 2,
        });
      }
      if (body.action === "remove") return sendJson(res, 200, { ok: true, removed: body.key || "bot" });
      if (body.action === "probe") {
        return sendJson(res, 200, { ok: true, name: body.key || "bot", guilds: 2, manageable: 2 });
      }
      if (body.action === "invite") {
        return sendJson(res, 200, { ok: true, url: invite, name: body.key || "bot", app_id: "1506915163704393849" });
      }
      return sendJson(res, 400, { ok: false, error: "unknown action" });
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
      // The server clamps these; the mock only has to echo what it was told so
      // the panel can prove it sent the number it showed.
      if (body.action === "target") supervisor.cycles_target = Math.max(0, Number(body.cycles) || 0);
      if (body.action === "retries") supervisor.retries = Math.max(0, Number(body.retries) || 0);
      if (body.action === "reset") {
        supervisor.attempts = 0;
        supervisor.crashes = 0;
        supervisor.history = [];
      }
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
  return new Promise((resolve, reject) => {
    server.on("error", reject);
    server.listen(port, "127.0.0.1", () => {
      server.off("error", reject);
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
