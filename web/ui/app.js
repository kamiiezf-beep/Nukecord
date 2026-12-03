/* Nukecord front end — plain JS, no framework, no build step. */

const $ = (id) => document.getElementById(id);
const api = (path, body) =>
  fetch(path, body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : { method: "GET" })
    .then(async (res) => {
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
      return data;
    });

const S = {
  panel: {},
  accounts: [],
  bots: [],
  guilds: [],
  omega: {},
  run: { active: false, kind: "", started: 0, elapsed: 0 },
  metrics: { msg_s: 0, pings: 0, bans: 0, rps: 48, phase: "" },
  sup: null,
  verify: { busy: false, ok: false, line: "", at: 0, guild: "", by_guild: {} },
  runs: [],
  openRun: "",
  picked: "",
  selected: new Set(),
  search: "",
  cycles: [],
  log: [],
  logSeq: 0,
  autoScroll: true,
  logFilter: "",
  connected: false,
  presets: {},
  content: { channel_messages: [], webhook_messages: [], media: [], files: [], attach_every: 0 },
  modules: [],
  modGuild: "",
  modBots: new Set(),
  modValues: {},
  modDry: false,
  cmdRows: [],
  cmdIndex: -1,
  appVersion: "",
};

/* ------------------------------------------------------------------ util */
const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
/* The first glyph of a name, not the first UTF-16 unit.
 *
 * `name[0]` on a server called "🎮 Arena" is half a surrogate pair, which
 * paints as U+FFFD in the icon tile. Array.from walks code points instead. */
const initial = (s) => (Array.from(String(s ?? "").trim())[0] || "?").toUpperCase();

function toast(text, bad = false) {
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = text;
  $("toasts").appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity 200ms";
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 220);
  }, 2600);
}

/* ------------------------------------------------------------------ nav */
const VIEWS = ["deploy", "modules", "content", "fleet", "autopilot", "log", "settings"];
async function loadLog() {
  try {
    const res = await api("/api/log");
    const rows = Array.isArray(res.rows) ? res.rows : [];
    $("log-body").innerHTML = "";
    S.log = [];
    for (const row of rows) addLogLine(row);
    const last = rows.length ? Number(rows[rows.length - 1].seq || 0) : 0;
    S.logSeq = Math.max(S.logSeq, last, Number(res.seq || 0));
  } catch (err) {
    toast("log failed: " + err.message, true);
  }
}

// The stream carries what happens next, and the panel is usually opened long
// after the server started — the Log view used to be blank until the next event.
// First look paints the ring and moves the marker past what the server sent.
function show(view) {
  VIEWS.forEach((name) => {
    const el = $("view-" + name);
    const on = name === view;
    el.classList.toggle("enter", on);
    if (on) el.scrollTop = 0;
  });
  document.querySelectorAll(".nav-item").forEach((btn) =>
    btn.classList.toggle("active", btn.dataset.view === view));
  if (view === "autopilot") drawSpark();
  if (view === "modules" && !S.modules.length) loadModules();
  if (view === "log" && !S.log.length) loadLog();
}
document.querySelectorAll(".nav-item").forEach((btn) =>
  btn.addEventListener("click", () => show(btn.dataset.view)));

/* ------------------------------------------------------- connection dot */
function setConn(kind, text) {
  const dot = $("conn-dot");
  dot.className = "dot" + (kind ? " " + kind : "");
  $("conn-text").textContent = text;
}

// The build number in the top bar. An older backend answers without one, so an
// empty value hides the chip instead of printing "v" and looking broken.
function renderVersion() {
  const chip = $("app-ver");
  const version = String(S.appVersion || "").trim();
  chip.textContent = version ? "v" + version : "";
  chip.hidden = !version;
  chip.title = version ? "Nukecord " + version + " — running in this window" : "";
}

/* -------------------------------------------------------------- presets */
const PRESETS = {
  safe:    { channels: 60,  messages: 3,  speed: "normal", note: "gentle. survives a cold bucket, no penalties." },
  fast:    { channels: 120, messages: 6,  speed: "fast",   note: "the working default. ~40 msg/s per bot." },
  extreme: { channels: 250, messages: 10, speed: "max",    note: "full budget. expect some 429s, governor absorbs them." },
  push:    { channels: 400, messages: 20, speed: "max",    note: "past the sane line. fastest, throttled hardest." },
};

/* The API pins every budget into the range the engine actually runs and echoes
   back the numbers it stored. Adopt that echo instead of the typed value, or the
   inputs would show 9000 while omega runs 500. Empty and non-numeric fields are
   skipped rather than sent as 0, which the server would floor to 1. */
async function saveOmega(fields) {
  const body = {};
  for (const [key, value] of Object.entries(fields)) {
    if (value === "" || value == null) continue;
    const n = Number(value);
    if (!Number.isFinite(n)) continue;
    body[key] = n;
  }
  if (!Object.keys(body).length) return S.omega;
  const res = await api("/api/settings", body);
  Object.assign(S.omega, res.omega || {});
  return S.omega;
}

/* --------------------------------------------------------------- render */
function render() {
  renderAccounts();
  renderContent();
  renderGuilds();
  renderBots();
  renderAuto();
  renderSettings();
  renderToggles();
  renderNav();
  renderEngine();
  renderPulse();
  renderRuns();
  renderModules();
}

function renderToggles() {
  // The switches were click-only: a saved nuke_all came back as an unticked
  // box after a reload while the button still said "Nuke all".
  $("tg-all").classList.toggle("on", !!S.panel.nuke_all);
  $("tg-dry").classList.toggle("on", !!S.panel.dry_run);
}

/* --------------------------------------------------------- recent runs */
function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(seconds || 0));
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  if (mins < 60) return `${mins}m ${String(total % 60).padStart(2, "0")}s`;
  return `${Math.floor(mins / 60)}h ${String(mins % 60).padStart(2, "0")}m`;
}

// A guild is stored as an id; a name is what the operator can place. The
// fallback is the id itself, because a record that outlived its server still
// has to say what it touched.
function guildName(id) {
  if (!id) return "";
  const named = (S.guilds || []).find((g) => g.id === id);
  return named ? guildLabel(named, S.guilds) : String(id);
}

function runGuildName(row) {
  return row && row.guild ? guildName(row.guild) : "";
}

function renderRuns() {
  const host = $("run-history");
  if (!host) return;
  const rows = S.runs || [];
  if (!rows.length) {
    host.innerHTML = `<div class="runs-empty">No runs yet.</div>`;
    return;
  }
  const head = `<div class="run-row head"><span>run</span><span>server / argv</span>`
    + `<span>took</span><span>code</span><span>pings</span><span>when</span></div>`;
  const detail = (row) => {
    const facts = row.facts || {};
    const hasFacts = Object.keys(facts).length > 0;
    const numbers = hasFacts
      ? `${facts.channels || 0} channels · ${facts.roles || 0} roles · ${facts.topics || 0} topics`
        + ` · ${facts.members || 0} members · ${facts.sampled_pings || 0} pings sampled`
      : "";
    const guildName = runGuildName(row);
    const rawGuild = guildName && guildName !== String(row.guild);
    return `
    <div class="run-detail">
      <div><b>argv</b><code>${esc((row.argv || []).join(" ")) || "—"}</code></div>
      <div><b>verdict</b>${esc(row.line || "—")}</div>
      ${row.stopped ? `<div><b>ending</b>you pressed Stop${row.code == null ? "" : ` · exit ${row.code}`}</div>` : ""}
      ${row.interrupted ? `<div><b>ending</b>the panel closed before this run finished</div>` : ""}
      ${numbers ? `<div><b>facts</b>${esc(numbers)}</div>` : ""}
      <div><b>guild</b>${esc(guildName || "—")}${rawGuild ? ` <code>${esc(row.guild)}</code>` : ""}`
      + ` <b>bots</b>${esc(row.bots || "—")}`
      + ` <b>id</b>${esc(row.id || "—")}</div>
    </div>`;
  };
  host.innerHTML = head + rows.map((row) => {
    const when = row.started ? new Date(row.started * 1000).toLocaleString("en-GB",
      { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "—";
    const took = row.interrupted ? "—" : row.ended && row.started ? fmtDuration(row.ended - row.started)
      : (row.started ? "running" : "—");
    const code = row.stopped ? `<span class="warn stopped" title="you pressed Stop">stopped</span>`
      : row.interrupted ? `<span class="warn interrupted" title="the panel closed mid-run">interrupted</span>`
      : row.code == null ? `<span class="warn">—</span>`
      : row.code === 0 ? `<span class="ok">0</span>` : `<span class="bad">${row.code}</span>`;
    const label = row.dry_run ? "dry run" : (row.kind || "run");
    const target = row.guild
      ? `guild ${esc(runGuildName(row))}`
      : (row.bots ? `bots ${esc(row.bots)}` : "");
    const open = row.id && row.id === S.openRun;
    return `<div class="run-row" data-id="${esc(row.id || "")}"><span class="k">${esc(label)}</span>`
      + `<span class="g">${target || esc((row.argv || []).slice(1, 4).join(" "))}</span>`
      + `<span>${took}</span><span>${code}</span>`
      + `<span>${fmt(row.pings || 0)}</span><span>${when}</span></div>`
      + (open ? detail(row) : "");
  }).join("");
}

$("run-history").addEventListener("click", (event) => {
  const row = event.target.closest(".run-row:not(.head)");
  if (!row || !row.dataset.id) return;
  // A row that cannot say what it ran is a notification, not a record. One
  // click opens the full argv and the verdict; another closes it.
  S.openRun = S.openRun === row.dataset.id ? "" : row.dataset.id;
  renderRuns();
});

/* --------------------------------------------------------------- pulse */
// The pulse, the one-second timer and every log line repaint the supervisor
// fields from server state. A field the operator has edited but not submitted
// must not be rewritten under them: clearing the retry budget to type a new one
// used to be undone a second later, and the click that followed sent the value
// the panel had restored instead of the one on screen.
const supDirty = { retries: false, target: false };

function applySup(sup) {
  if (!sup) return;
  S.sup = sup;
  renderPulse();
  renderAuto();
  renderNav();
}

function renderPulse() {
  const pulse = $("pulse");
  const sup = S.sup;
  const running = !!S.run.active;
  const target = (sup && sup.cycles_target) || 0;
  const verified = (sup && sup.cycles_ok) || 0;
  const complete = !!sup && target > 0 && verified >= target;
  // A finished run keeps its strip: the number that just landed is the whole
  // point of watching. It clears when the counters are reset or a new run arms.
  if (!sup || (!sup.enabled && !running && !complete)) {
    pulse.hidden = true;
    return;
  }
  pulse.hidden = false;
  const progress = sup.progress || {};
  pulse.style.setProperty("--pct", `${Math.max(0, Math.min(100, progress.pct || 0)).toFixed(1)}%`);
  pulse.classList.toggle("wait", !!sup.enabled && (sup.retry_in || 0) > 0);
  pulse.classList.toggle("dead", !sup.enabled && running);
  pulse.classList.toggle("done", complete && !sup.enabled);
  $("pulse-text").textContent = progress.line || "—";
  $("pulse-next").innerHTML = progress.next_move
    ? `<b>next</b> ${esc(progress.next_move)}`
    : "";
}

function renderNav() {
  $("nav-deploy").textContent = S.guilds.length ? String(S.guilds.length) : "";
  $("nav-fleet").textContent = S.bots.length ? `${S.bots.filter((b) => b.ok).length}/${S.bots.length}` : "";
  $("nav-auto").textContent = S.run.active && S.run.kind === "autopilot" ? "live" : "";
  const navMod = $("nav-modules");
  if (navMod) navMod.textContent = S.modules.length ? String(S.modules.length) : "";
}

function renderEngine() {
  const running = S.run.active;
  $("rail-engine").textContent = running
    ? `${S.run.kind} · ${Math.floor(S.run.elapsed || 0)}s`
    : "idle";
}

function renderAccounts() {
  const account = S.accounts.find((a) => a.token === S.panel.account) || S.accounts[0];
  if (account) {
    S.panel.account = account.token;
    $("acct-name").textContent = account.label;
    $("acct-avatar").src = account.avatar || "";
    $("acct-avatar").style.display = account.avatar ? "" : "none";
  } else {
    $("acct-name").textContent = "no account";
    $("acct-avatar").style.display = "none";
  }
}

function renderGuilds() {
  const grid = $("server-grid");
  const query = S.search.toLowerCase();
  const rows = S.guilds.filter((g) => !query || g.name.toLowerCase().includes(query));
  if (!rows.length) {
    grid.innerHTML = `<div class="empty">${
      S.guilds.length
        ? "No server matches that search."
        : "No servers yet. Add a bot token in Fleet, take its invite link, and accept it in the server — no operator account needed."
    }</div>`;
  } else {
    grid.innerHTML = rows.map((guild) => {
      const picked = guild.id === S.picked;
      const dots = S.bots.map((bot) => {
        const inGuild = guild.bots[bot.key];
        return `<span class="bdot ${inGuild ? "in" : bot.ok ? "" : "dead"}" title="${esc(bot.name)}: ${inGuild ? "present" : "absent"}"></span>`;
      }).join("");
      // The hash and the id come from Discord, but they arrive through a JSON
      // body and land inside an attribute — escape them like any other field.
      const icon = guild.icon
        ? `<img src="https://cdn.discordapp.com/icons/${esc(guild.id)}/${esc(guild.icon)}.png?size=64" alt="">`
        : esc(initial(guild.name));
      // The badge answers the question the card is for: was this one actually
      // built, and when was the last time anyone looked? A guild that was never
      // read back says so instead of pretending to be fine.
      const seen = (S.verify && S.verify.by_guild && S.verify.by_guild[guild.id]) || null;
      const badge = seen && seen.line
        ? `<span class="server-verify ${seen.ok ? "ok" : "bad"}" title="${esc(seen.line)}">${seen.channels} ch · ${seen.ok ? "ok" : "mismatch"}</span>`
        : `<span class="server-verify">unverified</span>`;
      return `
        <button class="server-card ${picked ? "picked" : ""}" data-guild="${guild.id}">
          <div class="server-top">
            <div class="server-icon">${icon}</div>
            <div class="server-meta">
              <div class="server-name">${esc(guild.name)}</div>
              <div class="server-sub">${fmt(guild.members)} members${guild.owner ? " · owner" : ""}${guild.operator === false ? " · bot only" : ""}</div>
            </div>
          </div>
          <div class="server-foot">
            <div class="server-dots">${dots}</div>
            ${badge}
          </div>
        </button>`;
    }).join("");
    grid.querySelectorAll(".server-card").forEach((card) =>
      card.addEventListener("click", () => {
        S.picked = card.dataset.guild;
        persist({ last_guild: S.picked });
        renderGuilds();
        renderActionBar();
      }));
  }
  renderActionBar();
}

function renderActionBar() {
  const all = !!S.panel.nuke_all;
  const guild = S.guilds.find((g) => g.id === S.picked);
  const btn = $("btn-nuke");
  const vbtn = $("btn-verify");
  const running = S.run.active;

  // Verify is always about one guild, so it stays off during a run and while
  // nuke-all is armed. A read-back against a server the fleet is still
  // writing to would report a half-built room as a failure.
  const verify = S.verify || {};
  vbtn.disabled = running || !!verify.busy || !guild;
  vbtn.classList.toggle("busy", !!verify.busy);
  vbtn.textContent = verify.busy ? "Reading…" : "Verify";
  // A disabled button with no reason reads as broken. Every branch says why.
  vbtn.title = running ? "a run is active — verify after it exits"
    : verify.busy ? "a read-back is already running"
    : !guild ? "pick a server first"
    : "Ask Discord what is actually in this server";
  const vall = $("btn-verify-all");
  if (vall) {
    // The sweep asks about every server the panel shows, so it needs at least
    // one and it is just as blocked by a running child as the single read.
    vall.disabled = running || !!verify.busy || !S.guilds.length;
    vall.title = running ? "a run is active — verify after it exits"
      : verify.busy ? "a read-back is already running"
      : !S.guilds.length ? "no servers yet — add a bot token in Fleet, then invite it"
      : "Read every server back, one at a time";
    // A sweep is a queue, not one call: name where it is, not just that it is
    // busy. One guild can take 45s and "Reading all…" for a minute reads as a
    // hang.
    const sweep = verify.sweep || {};
    vall.textContent = sweep.total
      ? `Reading ${Math.min((sweep.done || 0) + 1, sweep.total)}/${sweep.total}…`
      : S.sweeping ? "Reading all…" : "Verify all";
  }
  const note = $("verify-note");
  if (verify.line) {
    note.hidden = false;
    note.textContent = verify.line;
    note.className = "action-sub " + (verify.ok ? "ok" : "bad");
  } else {
    note.hidden = true;
  }

  if (running) {
    btn.textContent = "Stop";
    btn.classList.add("stop");
    btn.disabled = false;
    $("action-note").innerHTML = `<b>${S.run.kind}</b> running · ${Math.floor(S.run.elapsed)}s · ${fmt(S.metrics.pings)} pings`;
    return;
  }
  btn.classList.remove("stop");
  btn.textContent = all ? "Nuke all" : "Nuke";
  btn.disabled = !(all || guild) || !S.selected.size;
  if (all) $("action-note").innerHTML = `Every server the fleet is in · <b>${S.selected.size}</b> bot(s)`;
  else if (guild) $("action-note").innerHTML = `<b>${esc(guild.name)}</b> · ${S.selected.size} bot(s) selected`;
  else $("action-note").textContent = "Pick a server to begin.";
}

function renderBots() {
  const grid = $("bot-grid");
  if (!S.bots.length) {
    grid.innerHTML = `<div class="empty">No bot tokens yet. Paste one above — it does not need an operator account.</div>`;
  } else {
    grid.innerHTML = S.bots.map((bot) => {
      const avatar = bot.avatar ? `<img src="${esc(bot.avatar)}" alt="">` : esc(initial(bot.name));
      const state = bot.ok ? `<span class="bot-state ok">live</span>` : `<span class="bot-state bad">dead</span>`;
      // The whole token flow lives on the card: invite it somewhere, ask Discord
      // whether it is still alive, or take it out of the fleet.
      return `
        <div class="bot-card ${bot.ok ? "" : "off"}">
          <div class="bot-avatar">${avatar}</div>
          <div class="bot-meta">
            <div class="bot-name" title="${esc(bot.error || bot.name)}">${esc(bot.name)}</div>
            <div class="bot-sub"><span>${bot.guilds} server(s)</span><span>${esc(bot.key)}</span></div>
          </div>
          <div class="bot-acts">
            <button class="bot-act" data-bot-invite="${bot.key}" title="Open the invite URL for this bot">Invite</button>
            <button class="bot-act" data-bot-check="${bot.key}" title="Identify the token and count its servers">Check</button>
            <button class="bot-act danger" data-bot-remove="${bot.key}" title="Remove this token from config.json">Remove</button>
          </div>
          ${state}
        </div>`;
    }).join("");
    grid.querySelectorAll("[data-bot-invite]").forEach((el) =>
      el.addEventListener("click", () => botAction(el.dataset.botInvite, "invite")));
    grid.querySelectorAll("[data-bot-check]").forEach((el) =>
      el.addEventListener("click", () => botAction(el.dataset.botCheck, "probe")));
    grid.querySelectorAll("[data-bot-remove]").forEach((el) =>
      el.addEventListener("click", () => {
        const bot = S.bots.find((b) => b.key === el.dataset.botRemove);
        openModal({
          title: `Remove ${bot ? bot.name : el.dataset.botRemove}?`,
          body: "The token is deleted from config.json. Nothing is sent to Discord — the bot stays in every server it is in.",
          kv: `<div>bot · <b>${esc(bot ? bot.name : el.dataset.botRemove)}</b></div>`,
          label: "Remove",
          go: () => botAction(el.dataset.botRemove, "remove"),
        });
      }));
  }

  // A preset is "picked" when the panel remembers it, or when the stored
  // numbers still match it — a fresh window with an empty localStorage should
  // still show the truth about what the engine is running.
  const presetPicked = (key, preset) =>
    S.panel.preset === key ||
    (S.omega.speed_preset === preset.speed &&
      Number(S.omega.channels) === preset.channels &&
      Number(S.omega.messages_per_channel) === preset.messages);

  $("presets").innerHTML = Object.entries(PRESETS).map(([key, preset]) => `
    <button class="preset ${presetPicked(key, preset) ? "picked" : ""}" data-preset="${key}">
      <div class="p-name">${key === "push" ? "Push it" : key[0].toUpperCase() + key.slice(1)}</div>
      <div class="p-note">${preset.note}</div>
      <div class="p-speed">engine: ${preset.speed}</div>
    </button>`).join("");
  $("presets").querySelectorAll(".preset").forEach((el) =>
    el.addEventListener("click", () => {
      const key = el.dataset.preset;
      const preset = PRESETS[key];
      S.panel.preset = key;
      S.omega.channels = preset.channels;
      S.omega.messages_per_channel = preset.messages;
      persist({ preset: key });
      // The preset owns both halves of the pacing: the budget it hands omega and
      // the engine timings the modules read. Sending only the counts left the
      // panel showing "safe" while the engine still ran at whatever speed the
      // config last held.
      saveOmega({
        channels: preset.channels,
        messages_per_channel: preset.messages,
        speed_preset: preset.speed,
      }).catch((err) => toast(err.message, true));
      renderBots();
      renderSettings();
      toast(`${key} preset — ${preset.channels} channels, ${preset.messages} msg each, engine ${preset.speed}`);
    }));
}

function renderAuto() {
  const sup = S.sup || {};
  const running = S.run.active && S.run.kind === "autopilot";
  const armed = !!sup.enabled;
  $("auto-hero").classList.toggle("on", armed || running);
  $("auto-title").textContent = armed ? (running ? "Armed · running" : "Armed · waiting") : "Disarmed";
  $("auto-title").classList.toggle("on", armed);
  $("btn-arm").classList.toggle("on", armed);
  $("auto-desc").textContent = armed
    ? "The supervisor owns this loop now: a crash is a restart, a quota wall is a wait, and the cycle count resumes from disk if the shell dies."
    : "Arm it and the loop runs on its own: full pipeline, read-back verify, heal on mismatch, then sleep and do it again. STOP kills the whole tree.";

  const history = (sup.history && sup.history.length) ? sup.history : S.cycles;
  const verified = sup.cycles_ok != null ? sup.cycles_ok : history.filter((c) => c.ok).length;
  const target = sup.cycles_target || 0;
  $("a-cycles").textContent = target
    ? `${verified}/${target}`
    : String(sup.cycles_done || 0);
  $("a-verified").textContent = verified;
  const last = sup.last_cycle || {};
  $("a-last").textContent = last.wall ? `${last.wall}s` : "—";
  $("a-pings").textContent = last.pings != null ? fmt(last.pings) : "—";
  $("a-retry").textContent = (sup.retry_in || 0) > 0
    ? `${Math.ceil(sup.retry_in)}s${sup.retries !== undefined ? ` · ${sup.attempts || 0}/${sup.retries}` : ""}`
    : "—";
  const egress = sup.egress || {};
  $("a-egress").textContent = !egress.pool || egress.route === "direct"
    ? "direct"
    : `${egress.route.replace(/^https?:\/\//, "")} · ${egress.rotations || 0} rot`;
  $("a-egress").style.color = (egress.rotations || 0) > 0 ? "var(--warn)" : "";

  if (!supDirty.target && document.activeElement !== $("sup-target")) {
    $("sup-target").value = target || "";
  }
  if ($("sup-retries") && !supDirty.retries && document.activeElement !== $("sup-retries")) {
    $("sup-retries").value = sup.retries === undefined ? "" : sup.retries;
  }
}

function renderSettings() {
  $("acct-list").innerHTML = S.accounts.length
    ? S.accounts.map((acct) => `
      <div class="row">
        <div class="grow">
          <div class="name">${esc(acct.label)} ${acct.ok ? "" : `<span class="bot-state bad" style="margin-left:8px">dead</span>`}</div>
          <div class="sub">${esc(acct.masked)} · ${acct.source} · ${acct.manageable} manageable</div>
        </div>
        <button class="btn ghost" data-drop="${esc(acct.token)}">Remove</button>
      </div>`).join("")
    : `<div class="empty">No accounts yet.</div>`;
  $("acct-list").querySelectorAll("[data-drop]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      try {
        await api("/api/tokens", { action: "remove", token: btn.dataset.drop });
        toast("account removed");
        await boot(true);
      } catch (err) { toast(err.message, true); }
    }));

  $("cfg-channels").value = S.omega.channels ?? "";
  $("cfg-messages").value = S.omega.messages_per_channel ?? "";
  $("cfg-conc").value = S.omega.channel_concurrency ?? "";
  $("cfg-path").textContent = S.config_path || "—";

  const bits = [];
  if (S.panel.last_guild) {
    const guild = S.guilds.find((g) => g.id === S.panel.last_guild);
    bits.push(guild ? guild.name : S.panel.last_guild);
  }
  if (S.panel.preset) bits.push(`${S.panel.preset} preset`);
  bits.push(`${S.selected.size} bot(s)`);
  $("persist-note").textContent = bits.join(" · ");
}

/* --------------------------------------------------------------- content */
// The pools are stored as arrays; the boxes are one-per-line. Converting here
// means a blank line never becomes a message that renders as nothing.
function poolLines(text) {
  return String(text || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function fmtBytes(n) {
  const size = Number(n) || 0;
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KiB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MiB`;
}

function baseName(ref) {
  const clean = String(ref || "").split("?")[0].split("#")[0].replace(/\/+$/, "");
  const parts = clean.split("/");
  return parts[parts.length - 1] || ref;
}

function contentRefs() {
  return (S.content && Array.isArray(S.content.media)) ? S.content.media : [];
}

const MEDIA_KINDS = {
  image: ["png", "jpg", "jpeg", "gif", "webp", "bmp", "avif"],
  video: ["mp4", "mov", "webm"],
  audio: ["mp3", "ogg", "wav"],
};

function extOf(name) {
  const clean = String(name || "").split("?")[0].split("#")[0];
  const dot = clean.lastIndexOf(".");
  return dot < 0 ? "" : clean.slice(dot + 1).toLowerCase();
}

function mediaKind(name) {
  const ext = extOf(name);
  const found = Object.keys(MEDIA_KINDS).find((kind) => MEDIA_KINDS[kind].includes(ext));
  return found || "file";
}

function thumbFor(ref, remote) {
  const kind = mediaKind(baseName(ref));
  const label = (extOf(baseName(ref)) || "file").slice(0, 4).toUpperCase();
  if (kind === "image") {
    // A remote ref is loaded straight from its host; a local one comes back
    // through /api/media/raw so the pool is the single source of truth.
    const src = remote ? ref : `/api/media/raw?name=${encodeURIComponent(ref)}`;
    return `<span class="media-thumb img" data-label="${esc(label)}"><img src="${esc(src)}" alt="" loading="lazy"></span>`;
  }
  return `<span class="media-thumb ${kind}">${kind === "video" ? "▶" : kind === "audio" ? "♪" : label}</span>`;
}

function renderContent() {
  const content = S.content || {};
  $("content-channel-msgs").value = (content.channel_messages || []).join("\n");
  $("content-webhook-msgs").value = (content.webhook_messages || []).join("\n");
  $("content-webhook-name").value = content.webhook_name || "";
  $("content-webhook-avatar").value = content.webhook_avatar || "";
  $("brand-keep").value = content.keep_branding ? "1" : "0";
  $("content-attach-every").value = content.attach_every ?? 0;
  $("content-channel-count").textContent = (content.channel_messages || []).length;
  $("content-webhook-count").textContent = (content.webhook_messages || []).length;
  const brand = content.brand || {};
  $("brand-name").value = brand.server_name || "";
  $("brand-description").value = brand.server_description || "";
  $("brand-icon").value = brand.server_icon_path || "";
  $("brand-banner").value = brand.server_banner_path || "";
  $("brand-splash").value = brand.server_splash_path || "";
  renderAttachHint();
  renderMedia();
  const badge = $("nav-content");
  if (badge) badge.textContent = contentRefs().length ? String(contentRefs().length) : "";
}

function renderAttachHint() {
  const every = Number($("content-attach-every").value || 0) || 0;
  const refs = contentRefs();
  const hint = !every
    ? "0 = text only"
    : !refs.length
      ? "no media yet — stays text only"
      : `one file every ${every} send${every === 1 ? "" : "s"}`;
  $("content-attach-hint").textContent = hint;
}

function renderMedia() {
  const host = $("media-list");
  const refs = contentRefs();
  const files = (S.content && S.content.files) || [];
  const sizes = new Map(files.map((file) => [file.name, file.size]));
  if (!refs.length && !files.length) {
    host.innerHTML = `<div class="media-empty">Nothing attached yet. The engine sends text only until one lands here.</div>`;
    return;
  }
  const chips = [];
  refs.forEach((ref) => {
    const remote = /^https?:\/\//i.test(ref);
    const name = baseName(ref);
    const size = remote ? "" : fmtBytes(sizes.get(ref));
    const meta = remote ? "url" : size ? "on disk" : "missing";
    chips.push(`
      <div class="media-chip${remote ? " remote" : ""}" data-ref="${esc(ref)}">
        ${thumbFor(ref, remote)}
        <span class="media-name" title="${esc(ref)}">${esc(name)}</span>
        <span class="media-meta">${meta}${size ? " · " + size : ""}</span>
        ${remote ? "" : `<button class="media-x" data-file="${esc(ref)}" title="Delete from disk">⌫</button>`}
        <button class="media-x" data-remove="${esc(ref)}" title="Take out of the pool">×</button>
      </div>`);
  });
  // Files sitting in the media folder but not in the pool are one click from
  // being sent, which is the whole point of dropping them there.
  files
    .filter((file) => !refs.includes(file.name))
    .forEach((file) => {
      chips.push(`
        <div class="media-chip spare">
          ${thumbFor(file.name, false)}
          <span class="media-name" title="${esc(file.name)}">${esc(file.name)}</span>
          <span class="media-meta">${fmtBytes(file.size)}</span>
          <button class="media-x add" data-add="${esc(file.name)}" title="Add to the pool">+</button>
        </div>`);
    });
  host.innerHTML = chips.join("");
  // A thumb that cannot load (dead URL, unsupported image) falls back to its
  // extension label rather than an empty tile.
  host.querySelectorAll(".media-thumb.img img").forEach((img) => {
    img.addEventListener("error", () => {
      const tile = img.parentElement;
      tile.classList.remove("img");
      tile.classList.add("file");
      tile.textContent = tile.dataset.label || "FILE";
    });
  });
  const hint = $("content-media-hint");
  if (hint) hint.textContent = `${refs.length} in the pool · ${files.length} on disk`;
}

function adoptContent(content) {
  if (!content) return;
  S.content = content;
  renderContent();
}

async function saveContent() {
  const body = {
    channel_messages: poolLines($("content-channel-msgs").value),
    webhook_messages: poolLines($("content-webhook-msgs").value),
    webhook_name: $("content-webhook-name").value.trim(),
    webhook_avatar: $("content-webhook-avatar").value.trim(),
    keep_branding: $("brand-keep").value === "1",
    brand: {
      server_name: $("brand-name").value.trim(),
      server_description: $("brand-description").value.trim(),
      server_icon_path: $("brand-icon").value.trim(),
      server_banner_path: $("brand-banner").value.trim(),
      server_splash_path: $("brand-splash").value.trim(),
    },
  };
  const raw = $("content-attach-every").value.trim();
  if (raw !== "") body.attach_every = Number(raw);
  const res = await api("/api/content", body);
  adoptContent(res.content);
  $("content-note").textContent = "saved";
  // Only take the label back if nothing newer has written it: a preview or a
  // media grab can own the note by the time this fires.
  setTimeout(() => {
    if ($("content-note").textContent === "saved") {
      $("content-note").textContent = "saved to config.json";
    }
  }, 1600);
}

async function putRefs(refs) {
  const res = await api("/api/content", { media: refs });
  adoptContent(res.content);
}

async function uploadMedia(file) {
  if (!file) return;
  // The server refuses anything over its own cap with a 413, after the bytes
  // have already crawled up the socket. Check first so the answer is a
  // sentence, not a status code, and use the server's limit rather than a
  // second copy of the number.
  const cap = Number((S.content.limits || {}).bytes) || 8 * 1024 * 1024;
  if (file.size > cap) {
    throw new Error(`${file.name} is ${fmtBytes(file.size)} - the pool takes ${fmtBytes(cap)} per file`);
  }
  const query = `/api/media?name=${encodeURIComponent(file.name)}`;
  const res = await fetch(query, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
  const refs = contentRefs();
  if (!refs.includes(data.name)) refs.push(data.name);
  await putRefs(refs);
  toast(`${data.name} · ${fmtBytes(data.size)} queued`);
}

async function deleteMedia(name) {
  const res = await fetch(`/api/media?name=${encodeURIComponent(name)}`, { method: "DELETE" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
  const refs = contentRefs().filter((ref) => ref !== name);
  await putRefs(refs);
  toast(`${name} removed`);
}

function addMediaUrl() {
  const input = $("media-url");
  const ref = input.value.trim();
  if (!ref) return;
  if (!/^https?:\/\//i.test(ref)) {
    toast("needs to start with http:// or https://", true);
    return;
  }
  const refs = contentRefs();
  if (refs.includes(ref)) {
    toast("already in the pool");
    return;
  }
  putRefs(refs.concat(ref))
    .then(() => { input.value = ""; toast("url queued — it is fetched when a run starts"); })
    .catch((err) => toast(err.message, true));
}

$("btn-content-save").addEventListener("click", async () => {
  try { await saveContent(); toast("content saved"); }
  catch (err) { toast(err.message, true); }
});

// Same URL box, other verb: pull the bytes down now and pool the file by name,
// so the pool stops depending on a host that might rot before the run.
async function grabMediaUrl() {
  const input = $("media-url");
  const button = $("btn-media-fetch");
  const ref = input.value.trim();
  if (!ref) return;
  if (!/^https?:\/\//i.test(ref)) {
    toast("needs to start with http:// or https://", true);
    return;
  }
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "grabbing…";
  try {
    const res = await api("/api/media/fetch", { urls: [ref] });
    const landed = (res.stored || []).map((row) => row.name);
    if (!landed.length) throw new Error((res.failed && res.failed[0] && res.failed[0].error) || "nothing landed");
    const refs = contentRefs();
    const merged = refs.concat(landed.filter((name) => !refs.includes(name)));
    adoptContent({ ...S.content, files: res.files || S.content.files });
    await putRefs(merged);
    input.value = "";
    toast(`grabbed ${landed.join(", ")}`);
  } catch (err) {
    toast(err.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

$("btn-media-fetch").addEventListener("click", grabMediaUrl);

// One message, one pooled file, sent through the bot's own REST token so the
// pool can be eyeballed in Discord without spending a nuke on it.
let previewStamp = 0;

async function sendPreview() {
  const button = $("btn-content-preview");
  const note = $("content-note");
  const label = button.textContent;
  // A reset from an earlier send must not wipe a newer result: six seconds is
  // plenty of time for a second click, and the second answer is the true one.
  const stamp = (previewStamp += 1);
  button.disabled = true;
  button.textContent = "sending…";
  note.textContent = "sending one message…";
  try {
    await saveContent();
    const res = await api("/api/preview", { message: "", attach: true });
    const shown = res.attachment || res.attachment_note || "text only";
    note.textContent = `sent to ${res.channel} · ${shown}`;
    toast(`preview landed in ${res.guild} ${res.channel}`);
  } catch (err) {
    note.textContent = "preview failed";
    toast(err.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
    setTimeout(() => {
      if (previewStamp === stamp) note.textContent = "saved to config.json";
    }, 6000);
  }
}

$("btn-content-preview").addEventListener("click", sendPreview);

// Save first, then push the same values at the picked server. Discord answers
// 200 for fields it silently drops (a banner on a guild with no boosts), so the
// report comes from the server's read-back, not from the status code.
async function applyBrand() {
  const button = $("btn-brand-apply");
  const status = $("brand-status");
  const label = button.textContent;
  if (!S.picked) { toast("pick a server first", true); return; }
  button.disabled = true;
  button.textContent = "applying…";
  status.textContent = "saving, then pushing at Discord…";
  try {
    await saveContent();
    const res = await api("/api/brand", { guild: S.picked });
    status.textContent = res.line;
    toast(res.line);
  } catch (err) {
    status.textContent = err.message;
    toast(err.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

async function pullBrand() {
  const button = $("btn-brand-pull");
  const status = $("brand-status");
  const label = button.textContent;
  if (!S.picked) { toast("pick a server first", true); return; }
  button.disabled = true;
  button.textContent = "reading.";
  status.textContent = "reading the server.";
  try {
    const res = await api(`/api/brand?guild=${encodeURIComponent(S.picked)}`);
    const live = res.guild || {};
    $("brand-name").value = live.name || "";
    $("brand-description").value = live.description || "";
    // The image paths stay as they are: Discord holds the bytes, not a local
    // file, so the note says which images are live instead of faking a path.
    await saveContent();
    const images = res.images || {};
    const held = Object.entries(images).filter(([, value]) => value).map(([field]) => field);
    status.textContent = held.length
      ? `pulled — live: ${held.join(", ")} · paths still point at your files`
      : "pulled — the server has no images set";
    toast(res.line || "pulled");
  } catch (err) {
    status.textContent = err.message;
    toast(err.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

$("btn-brand-pull").addEventListener("click", pullBrand);
$("btn-brand-apply").addEventListener("click", applyBrand);

/* --------------------------------------------------------- guild settings */
// The five switches a guild always has. Read fills the controls from Discord,
// apply sends what the controls show and reports the read-back, not the 200.
function adoptGuildSettings(settings) {
  const s = settings || {};
  if (s.verification_level != null) $("guild-verification").value = String(s.verification_level);
  if (s.explicit_content_filter != null) $("guild-filter").value = String(s.explicit_content_filter);
  if (s.default_notifications != null) $("guild-notifications").value = String(s.default_notifications);
  if (s.afk_timeout != null) $("guild-afk").value = String(s.afk_timeout);
  if (s.preferred_locale) $("guild-locale").value = s.preferred_locale;
}

function pickedGuildSettings() {
  return {
    verification_level: Number($("guild-verification").value),
    explicit_content_filter: Number($("guild-filter").value),
    default_notifications: Number($("guild-notifications").value),
    afk_timeout: Number($("guild-afk").value),
    preferred_locale: $("guild-locale").value.trim(),
  };
}

async function readGuildSettings() {
  const button = $("btn-guild-read");
  const status = $("guild-status");
  const label = button.textContent;
  if (!S.picked) { toast("pick a server first", true); return; }
  button.disabled = true;
  button.textContent = "reading.";
  try {
    const res = await api(`/api/settings/guild?guild=${encodeURIComponent(S.picked)}`);
    adoptGuildSettings(res.settings);
    status.textContent = `read from ${res.guild?.name || S.picked}`;
    toast("settings read");
  } catch (err) {
    status.textContent = err.message;
    toast(err.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

async function applyGuildSettings() {
  const button = $("btn-guild-save");
  const status = $("guild-status");
  const label = button.textContent;
  if (!S.picked) { toast("pick a server first", true); return; }
  button.disabled = true;
  button.textContent = "applying.";
  status.textContent = "pushing at Discord.";
  try {
    const res = await api("/api/settings/guild", {
      guild: S.picked,
      settings: pickedGuildSettings(),
    });
    adoptGuildSettings(res.settings);
    status.textContent = res.line;
    toast(res.line);
  } catch (err) {
    status.textContent = err.message;
    toast(err.message, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

$("btn-guild-read").addEventListener("click", readGuildSettings);
$("btn-guild-save").addEventListener("click", applyGuildSettings);

$("content-attach-every").addEventListener("input", renderAttachHint);
$("content-attach-every").addEventListener("change", () => {
  const value = Number($("content-attach-every").value || 0);
  api("/api/content", { attach_every: clamp(Number.isFinite(value) ? value : 0, 0, 100) })
    .then((res) => adoptContent(res.content))
    .catch((err) => toast(err.message, true));
});

$("btn-media-url").addEventListener("click", addMediaUrl);
$("media-url").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    addMediaUrl();
  }
});

$("media-drop").addEventListener("click", () => $("media-file").click());
$("media-file").addEventListener("change", async (event) => {
  const files = Array.from(event.target.files || []);
  for (const file of files) {
    try { await uploadMedia(file); }
    catch (err) { toast(err.message, true); }
  }
  event.target.value = "";
});

["dragenter", "dragover"].forEach((type) =>
  $("media-drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("media-drop").classList.add("hot");
  }));

["dragleave", "drop"].forEach((type) =>
  $("media-drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("media-drop").classList.remove("hot");
  }));

$("media-drop").addEventListener("drop", async (event) => {
  const files = Array.from((event.dataTransfer && event.dataTransfer.files) || []);
  if (!files.length) {
    const url = (event.dataTransfer && event.dataTransfer.getData("text/uri-list")) || "";
    const first = url.split(/\r?\n/).find((line) => /^https?:\/\//i.test(line.trim()));
    if (first) {
      $("media-url").value = first.trim();
      addMediaUrl();
    }
    return;
  }
  for (const file of files) {
    try { await uploadMedia(file); }
    catch (err) { toast(err.message, true); }
  }
});

$("media-list").addEventListener("click", async (event) => {
  const remove = event.target.closest("[data-remove]");
  if (remove) {
    const ref = remove.dataset.remove;
    try { await putRefs(contentRefs().filter((item) => item !== ref)); toast("taken out of the pool"); }
    catch (err) { toast(err.message, true); }
    return;
  }
  const add = event.target.closest("[data-add]");
  if (add) {
    try { await putRefs(contentRefs().concat(add.dataset.add)); toast("added to the pool"); }
    catch (err) { toast(err.message, true); }
    return;
  }
  const wipe = event.target.closest("[data-file]");
  if (wipe) {
    try { await deleteMedia(wipe.dataset.file); }
    catch (err) { toast(err.message, true); }
  }
});

/* --------------------------------------------------------------- spark */
function drawSpark() {
  const canvas = $("spark");
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(rect.width * dpr));
  canvas.height = Math.max(1, Math.floor(rect.height * dpr));
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const w = rect.width, h = rect.height;
  ctx.clearRect(0, 0, w, h);

  const history = (S.sup && S.sup.history && S.sup.history.length) ? S.sup.history : S.cycles;
  const data = history.map((c) => c.pings).slice(-24);
  if (data.length < 2) {
    $("spark-note").textContent = "waiting for the first cycle";
    return;
  }
  const max = Math.max(...data, 1);
  const step = w / (data.length - 1);
  const pad = 8;

  ctx.beginPath();
  data.forEach((value, index) => {
    const x = index * step;
    const y = h - pad - (value / max) * (h - pad * 2);
    index ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  });
  ctx.strokeStyle = "#3ddc97";
  ctx.lineWidth = 1.6;
  ctx.lineJoin = "round";
  ctx.stroke();

  ctx.lineTo(w, h);
  ctx.lineTo(0, h);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, "rgba(61,220,151,0.18)");
  grad.addColorStop(1, "rgba(61,220,151,0)");
  ctx.fillStyle = grad;
  ctx.fill();

  $("spark-note").textContent = `${data.length} cycles · peak ${fmt(max)} pings`;
}
window.addEventListener("resize", () => {
  if ($("view-autopilot").classList.contains("enter")) drawSpark();
});

/* ------------------------------------------------------------------ log */
function addLogLine(row) {
  S.log.push(row);
  if (S.log.length > 4000) S.log.shift();
  const body = $("log-body");
  if (S.logFilter && !row.text.toLowerCase().includes(S.logFilter)) return;

  const atBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 60;
  const el = document.createElement("div");
  el.className = "log-line " + (row.level || "info");
  const time = new Date((row.ts || 0) * 1000).toLocaleTimeString("en-GB", { hour12: false });
  el.innerHTML = `<span class="t">${time}</span><span class="m">${esc(row.text)}</span>`;
  body.appendChild(el);
  while (body.childElementCount > 3000) body.firstChild.remove();
  if (S.autoScroll && atBottom) body.scrollTop = body.scrollHeight;
  harvestCycle(row.text);
}

function harvestCycle(text) {
  const cycle = /cycle (\d+) fleet \(([a-z-]+)\): (\d+)\/(\d+) clean · ([\d,]+) pings · ([\d.]+) msg\/s best · (\d+)s/.exec(text);
  if (cycle) {
    S.cycles.push({
      n: Number(cycle[1]),
      mode: cycle[2],
      clean: Number(cycle[3]),
      bots: Number(cycle[4]),
      pings: Number(cycle[5].replace(/,/g, "")),
      rate: Number(cycle[6]),
      seconds: Number(cycle[7]),
      ok: Number(cycle[3]) === Number(cycle[4]),
    });
    renderAuto();
    if ($("view-autopilot").classList.contains("enter")) drawSpark();
    return;
  }
  const verdict = /cycle (\d+) (ok|NOT OK)/.exec(text);
  if (verdict && S.cycles.length) {
    const last = S.cycles[S.cycles.length - 1];
    if (last.n === Number(verdict[1])) last.ok = verdict[2] === "ok";
    renderAuto();
  }
}

function rebuildLog() {
  $("log-body").innerHTML = "";
  const body = $("log-body");
  const filter = S.logFilter;
  S.log.slice(-1200).forEach((row) => {
    if (filter && !row.text.toLowerCase().includes(filter)) return;
    const el = document.createElement("div");
    el.className = "log-line " + (row.level || "info");
    const time = new Date((row.ts || 0) * 1000).toLocaleTimeString("en-GB", { hour12: false });
    el.innerHTML = `<span class="t">${time}</span><span class="m">${esc(row.text)}</span>`;
    body.appendChild(el);
  });
  body.scrollTop = body.scrollHeight;
}

/* ------------------------------------------------------------------ sse */
// A read-back describes the room as it was when the read ran. A finished run
// rewrites the room, so every badge from before it is a picture of a room that
// no longer exists — the deploy card was still claiming "46 ch · ok" for a
// guild holding one channel. Dropping the stale entries makes the card say
// "unverified" until someone looks again, which is the truth.
function dropStaleVerify(prev, next) {
  if (!prev || !next) return;
  if (!prev.active || next.active) return;
  if (!S.verify) return;
  S.verify = { ...S.verify, by_guild: {}, line: "", ok: undefined };
}

function connectStream() {
  const source = new EventSource("/api/stream");
  source.onopen = () => { setConn("live", "connected"); S.connected = true; if (!S.log.length) loadLog(); };
  source.onerror = () => { setConn("dead", "reconnecting"); S.connected = false; };
  source.onmessage = (event) => {
    const payload = JSON.parse(event.data);
    if (payload.type === "run") {
      dropStaleVerify(S.run, payload.run);
      S.run = payload.run;
      S.metrics = payload.metrics;
      applySup(payload.supervisor);
      if (payload.verify) S.verify = payload.verify;
      if (payload.runs) { S.runs = payload.runs; renderRuns(); }
      renderMeters();
      renderActionBar();
      renderNav();
      renderEngine();
      return;
    }
    if (payload.seq) {
      if (payload.seq <= S.logSeq) return;
      S.logSeq = payload.seq;
      addLogLine(payload);
    }
  };
}

function renderMeters() {
  const m = S.metrics || {};
  const rate = m.msg_s || 0;
  $("m-rate").innerHTML = `${rate.toFixed(1)}<span class="unit">m/s</span>`;
  $("m-rate").className = "v" + (rate > 0 ? " live" : "");
  $("m-bans").innerHTML = `${fmt(m.bans || 0)}<span class="unit">/s</span>`;
  $("m-pings").textContent = fmt(m.pings || 0);
  // 0 is a reading, not a missing value: a fully throttled governor reports
  // rps 0, and `|| 48` painted that as a healthy 48 with a green class.
  const rps = Number.isFinite(Number(m.rps)) && m.rps !== null ? Number(m.rps) : 48;
  $("m-gov").innerHTML = `${Math.round(rps)}<span class="unit">rps</span>`;
  $("m-gov").className = "v" + (rps < 30 ? " bad" : rps < 44 ? " warn" : " live");
  $("m-phase").textContent = m.phase || "idle";
  $("m-phase").className = "v" + (S.run.active ? " live" : "");
}

/* ----------------------------------------------------------- persistence */
let saveTimer = null;
function persist(patch) {
  Object.assign(S.panel, patch);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    api("/api/panel", patch).catch(() => {});
  }, 220);
}

/* ------------------------------------------------------------------ boot */
async function boot(force = false) {
  try {
    setConn("busy", "loading");
    const data = await api("/api/state" + (force ? "?force=1" : ""));
    S.panel = data.panel || {};
    S.accounts = data.accounts || [];
    S.bots = data.bots || [];
    S.guilds = data.guilds || [];
    S.omega = data.omega || {};
    S.content = data.content || S.content;
    S.run = data.run || S.run;
    S.metrics = data.metrics || S.metrics;
    S.sup = data.supervisor || S.sup;
    if (data.verify) S.verify = data.verify;
    S.runs = data.runs || [];
    S.config_path = data.config_path;
    S.appVersion = data.app_version || "";
    renderVersion();

    S.picked = S.panel.last_guild && S.guilds.some((g) => g.id === S.panel.last_guild)
      ? S.panel.last_guild : (S.guilds[0] ? S.guilds[0].id : "");
    S.selected = new Set((S.panel.selected || []).filter((key) => S.bots.some((b) => b.key === key)));
    if (!S.selected.size) S.selected = new Set(S.bots.filter((b) => b.ok).map((b) => b.key));

    render();
    renderMeters();
    setConn("live", "connected");
    if (!S.modules.length) loadModules();
  } catch (err) {
    setConn("dead", "offline");
    toast("state failed: " + err.message, true);
  }
}

/* ---------------------------------------------------------------- wiring */
$("guild-search").addEventListener("input", (event) => {
  S.search = event.target.value;
  renderGuilds();
});

$("btn-refresh").addEventListener("click", () => boot(true));
$("btn-fleet-refresh").addEventListener("click", () => boot(true));

$("tg-all").addEventListener("click", () => {
  const on = !S.panel.nuke_all;
  $("tg-all").classList.toggle("on", on);
  persist({ nuke_all: on });
  renderActionBar();
});

$("tg-dry").addEventListener("click", () => {
  const on = !S.panel.dry_run;
  $("tg-dry").classList.toggle("on", on);
  persist({ dry_run: on });
  renderActionBar();
  toast(on ? "dry run on — nothing reaches Discord" : "dry run off");
});

$("tg-scroll").addEventListener("click", () => {
  S.autoScroll = !S.autoScroll;
  $("tg-scroll").classList.toggle("on", S.autoScroll);
});

$("log-search").addEventListener("input", (event) => {
  S.logFilter = event.target.value.toLowerCase();
  rebuildLog();
});

$("btn-clear-log").addEventListener("click", () => {
  S.log = [];
  $("log-body").innerHTML = "";
});

$("btn-export-log").addEventListener("click", () => {
  // A real download, not window.open: the server sends it as an attachment,
  // and a click on a synthetic anchor keeps the page exactly where it is.
  const a = document.createElement("a");
  a.href = "/api/log/export";
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast("log export started");
});

/* -------------------------------------------------------- key bindings */
// One-key navigation, the way a terminal-driven hand expects. Never fires
// while typing: the command box and every field keep their own keys.
const VIEW_KEYS = { 1: "deploy", 2: "modules", 3: "content", 4: "fleet", 5: "autopilot", 6: "log", 7: "settings" };

function typingIn(event) {
  const el = event.target;
  if (!el || !el.tagName) return false;
  const tag = el.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable;
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if ($("modal").classList.contains("show")) {
      closeModal();
      event.preventDefault();
    } else if (S.openRun) {
      S.openRun = "";
      renderRuns();
      event.preventDefault();
    }
    return;
  }
  if (typingIn(event) || event.ctrlKey || event.metaKey || event.altKey) return;
  if (VIEW_KEYS[event.key]) {
    show(VIEW_KEYS[event.key]);
    event.preventDefault();
    return;
  }
  if (event.key === "/") {
    $("cmd").focus();
    event.preventDefault();
    return;
  }
  if (event.key === "v") {
    if (!$("btn-verify").disabled) runVerify();
    event.preventDefault();
    return;
  }
  if (event.key === "n" && !S.run.active) {
    if (!$("btn-nuke").disabled) $("btn-nuke").click();
    event.preventDefault();
  }
});

/* ---------------------------------------------------------------- modal */
let modalGo = null;

function openModal({ title, body, kv, label, go }) {
  $("modal-title").textContent = title;
  $("modal-body").textContent = body;
  $("modal-kv").innerHTML = kv || "";
  $("modal-go").textContent = label || "Send it";
  modalGo = go || null;
  $("modal").classList.add("show");
}

function closeModal() {
  $("modal").classList.remove("show");
  modalGo = null;
}

$("modal-cancel").addEventListener("click", closeModal);
$("modal").addEventListener("click", (event) => {
  if (event.target === $("modal")) closeModal();
});
$("modal-go").addEventListener("click", async () => {
  const go = modalGo;
  closeModal();
  if (!go) return;
  try { await go(); } catch (err) { toast(err.message, true); }
});

/* ------------------------------------------------------------- run paths */
async function runNuke(spec) {
  if (spec.channels || spec.messages) {
    await saveOmega({ channels: spec.channels, messages_per_channel: spec.messages });
  }
  await api("/api/nuke", {
    guild: spec.guild,
    all: spec.all,
    bots: spec.bots,
    dry_run: !!S.panel.dry_run,
  });
  toast("fleet launched");
  show("log");
}

async function armSpec(spec) {
  await api("/api/supervisor", { action: "arm", spec });
  toast(spec.cycles ? `supervisor armed — ${spec.cycles} cycles` : "supervisor armed");
  show("autopilot");
}

function openSpec(spec) {
  if (spec.intent === "stop") {
    openModal({
      title: "Stop everything?",
      body: spec.summary,
      kv: `<div>scope · <b>every child process</b></div><div>supervisor · <b>disarmed</b></div>`,
      label: "Stop",
      go: () => stopRun(),
    });
    return;
  }
  const lines = [
    `<div>target · <b>${esc(spec.all ? "every server the fleet is in" : guildName(spec.guild))}</b></div>`,
    `<div>bots · <b>${spec.bots.join(", ")}</b></div>`,
    `<div>budget · <b>${spec.channels}</b> channels × <b>${spec.messages}</b> msg = <b>${fmt(spec.per_cycle)}</b> pings per pass</div>`,
  ];
  if (spec.intent === "autopilot") {
    lines.push(
      `<div>cycles · <b>${spec.cycles || "until stopped"}</b> · every <b>${Math.round(spec.interval)}s</b></div>`
    );
  }
  const loop = spec.intent === "autopilot";
  openModal({
    title: `Spec · ${loop ? "autopilot" : spec.dry ? "dry run" : "one pass"}`,
    body: spec.summary,
    kv: lines.join(""),
    label: loop ? "Arm it" : "Send it",
    go: () => (loop ? armSpec(spec) : runNuke(spec)),
  });
}

$("btn-nuke").addEventListener("click", () => {
  if (S.run.active) return stopRun();
  const all = !!S.panel.nuke_all;
  const guild = S.guilds.find((g) => g.id === S.picked);
  if (!all && !guild) return toast("pick a server first", true);
  if (!S.selected.size) return toast("tick at least one bot", true);

  const spec = {
    intent: "nuke",
    all,
    dry: !!S.panel.dry_run,
    guild: all ? "" : S.picked,
    bots: [...S.selected],
    channels: S.omega.channels,
    messages: S.omega.messages_per_channel,
    per_cycle: S.selected.size * (S.omega.channels || 0) * (S.omega.messages_per_channel || 0),
    summary: all
      ? `One pass over every server the fleet is in with ${S.selected.size} bot(s).`
      : `One pass over ${guild.name} with ${S.selected.size} bot(s).`,
  };
  if (spec.dry) spec.summary = `DRY RUN — nothing reaches Discord. ${spec.summary}`;
  openSpec(spec);
});

async function stopRun() {
  try {
    await api("/api/stop", {});
    toast("stop requested");
  } catch (err) { toast(err.message, true); }
}

async function runVerify() {
  const guild = S.guilds.find((g) => g.id === S.picked);
  if (!guild) return toast("pick a server first", true);
  if (S.verify && S.verify.busy) return;
  S.verify = { ...(S.verify || {}), busy: true };
  renderActionBar();
  try {
    const res = await api("/api/verify", { guild: guild.id });
    S.verify = { busy: false, ok: !!res.verify?.ok, line: res.line || "",
                 at: Date.now() / 1000, guild: guild.id,
                 by_guild: res.by_guild || (S.verify && S.verify.by_guild) || {} };
    toast(res.line || "read back", !res.verify?.ok);
  } catch (err) {
    S.verify = { ...(S.verify || {}), busy: false };
    toast(err.message, true);
  }
  renderActionBar();
  renderGuilds();
}

$("btn-verify").addEventListener("click", runVerify);

async function runVerifyAll() {
  if (!S.guilds.length) return toast("no servers to read back", true);
  if (S.verify && S.verify.busy) return;
  S.sweeping = true;
  S.verify = { ...(S.verify || {}), busy: true };
  renderActionBar();
  try {
    const res = await api("/api/verify_all", { guilds: S.guilds.map((g) => g.id) });
    S.verify = { ...(S.verify || {}), busy: false, by_guild: res.by_guild || {} };
    // A server the sweep never reached is not a failure: nobody asked Discord.
    // Painting the toast red for it told the operator their servers were broken
    // when the budget simply ran out - the same mistake the summary line made.
    const bad = (res.results || []).filter((row) => !row.ok && !row.unread);
    toast(res.line || "read back", bad.length > 0);
  } catch (err) {
    S.verify = { ...(S.verify || {}), busy: false };
    toast(err.message, true);
  }
  S.sweeping = false;
  renderActionBar();
  renderGuilds();
}

$("btn-verify-all").addEventListener("click", runVerifyAll);

$("btn-arm").addEventListener("click", async () => {
  const armed = !!(S.sup && S.sup.enabled);
  try {
    if (armed) {
      await api("/api/supervisor", { action: "disarm" });
      await api("/api/stop", {});
      toast("supervisor disarmed");
      return;
    }
    if (!S.selected.size) return toast("tick at least one bot on Deploy", true);
    const spec = {
      guild: S.panel.nuke_all ? "" : S.picked,
      all: !!S.panel.nuke_all,
      bots: [...S.selected],
      channels: S.omega.channels,
      messages: S.omega.messages_per_channel,
      interval: 120,
      cycles: Number($("sup-target").value) || 0,
      retries: $("sup-retries") && $("sup-retries").value !== ""
        ? Number($("sup-retries").value) : undefined,
    };
    if (!spec.guild && !spec.all) return toast("pick a server first", true);
    await armSpec(spec);
  } catch (err) { toast(err.message, true); }
});

// An edit is the operator's intent until it is answered. Without this, the next
// repaint put the server's number back while the click was still in flight.
$("sup-target").addEventListener("input", () => { supDirty.target = true; });
$("sup-retries").addEventListener("input", () => { supDirty.retries = true; });

$("btn-set-target").addEventListener("click", async () => {
  try {
    const res = await api("/api/supervisor", {
      action: "target",
      cycles: Number($("sup-target").value) || 0,
    });
    supDirty.target = false;
    applySup(res.supervisor);
    toast(res.supervisor.cycles_target
      ? `target set — ${res.supervisor.cycles_target} cycles`
      : "target cleared — runs until stopped");
  } catch (err) { toast(err.message, true); }
});

$("btn-set-retries").addEventListener("click", async () => {
  try {
    const raw = $("sup-retries").value;
    if (!raw.trim()) return toast("type a retry count, or 0 for no retries", true);
    const res = await api("/api/supervisor", {
      action: "retries",
      retries: Number(raw),
    });
    supDirty.retries = false;
    applySup(res.supervisor);
    const n = res.supervisor.retries;
    toast(n === 0 ? "retries off — a crash stops the loop"
      : `retry budget set — ${n} attempt${n === 1 ? "" : "s"} after a crash`);
  } catch (err) { toast(err.message, true); }
});

$("btn-reset-sup").addEventListener("click", async () => {
  try {
    const res = await api("/api/supervisor", { action: "reset" });
    applySup(res.supervisor);
    toast("counters reset");
  } catch (err) { toast(err.message, true); }
});

$("btn-add-token").addEventListener("click", async () => {
  const token = $("new-token").value.trim();
  if (!token) return toast("paste a token first", true);
  const btn = $("btn-add-token");
  btn.disabled = true;
  btn.textContent = "Checking…";
  try {
    const res = await api("/api/tokens", { action: "add", token });
    $("new-token").value = "";
    toast(`added ${res.label}`);
    await boot(true);
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "Add account";
  }
});

$("btn-save-cfg").addEventListener("click", async () => {
  try {
    await saveOmega({
      channels: $("cfg-channels").value,
      messages_per_channel: $("cfg-messages").value,
      channel_concurrency: $("cfg-conc").value,
    });
    renderSettings();
    toast("budget saved");
    renderActionBar();
  } catch (err) { toast(err.message, true); }
});

$("btn-forget").addEventListener("click", () => {
  persist({ last_guild: "", selected: [], preset: "" });
  S.picked = "";
  S.selected = new Set();
  render();
  toast("remembered state cleared");
});

$("btn-copy-path").addEventListener("click", () => {
  navigator.clipboard.writeText(S.config_path || "").then(
    () => toast("path copied"),
    () => toast("clipboard blocked", true));
});

$("account-chip").addEventListener("click", () => {
  if (S.accounts.length < 2) return show("settings");
  const current = S.accounts.findIndex((a) => a.token === S.panel.account);
  const next = S.accounts[(current + 1) % S.accounts.length];
  S.panel.account = next.token;
  persist({ account: next.token });
  renderAccounts();
  toast(`switched to ${next.label}`);
});

/* ---------------------------------------------------------------- modules */
// Bound once, at load. The button is part of the static scope bar; renderModules
// repaints the note beside it, not the button, so re-binding inside the render
// would stack one handler per paint.
$("mod-dry").addEventListener("click", () => {
  S.modDry = !S.modDry;
  renderModules();
});

// Same reason: the target picker is static markup, so the handler belongs here
// and not inside the render. Without it the select was a painted control with
// no listener at all — every pick was overwritten by the next render and the
// run always went to whatever guild happened to be first.
$("mod-guild").addEventListener("change", (event) => {
  S.modGuild = event.target.value;
  renderModules();
});

// The Refresh button in the modules header had no handler either: it promised to
// re-read the fleet and the catalogue and did nothing at all.
$("btn-modules-refresh").addEventListener("click", async () => {
  await boot(true);
  await loadModules();
  toast("fleet and catalogue re-read");
});

// The ten original attacks. Names, summaries, fields and defaults all come from
// tools/modules.py, so a card here and the process it starts cannot disagree.
async function loadModules() {
  try {
    const res = await api("/api/modules");
    S.modules = res.modules || [];
    const known = new Set((res.bots || []).map((bot) => bot.key));
    const kept = [...(S.modBots || [])].filter((key) => known.has(key));
    S.modBots = new Set(kept.length ? kept : known);
    if (!res.busy && !S.modGuild) S.modGuild = S.picked || "";
    if (!S.modGuild && (res.guilds || []).length) S.modGuild = res.guilds[0].id;
    renderModules();
  } catch (err) {
    toast("modules failed: " + err.message, true);
  }
}

// A name is only useful when it is unique. Two servers can share one — a fleet
// in a nuked range guild and the operator's own guild both called the same thing
// is the normal case, not a corner one — so the id tail is appended whenever the
// name repeats. The picker, the scope note and the spec all call this, or the
// panel can name three different targets with the same word.
function guildLabel(guild, guilds) {
  if (!guild) return "every server the fleet is in";
  const name = (guild.name || "").toLowerCase();
  const dupes = (guilds || []).filter((g) => (g.name || "").toLowerCase() === name).length > 1;
  return `${guild.name}${dupes ? ` · ${String(guild.id).slice(-6)}` : ""}`;
}

function renderModules() {
  const grid = $("mod-grid");
  const sel = $("mod-guild");
  const guilds = S.guilds || [];
  if (!sel.dataset.built || sel.dataset.built !== guilds.map((g) => g.id).join(",")) {
    sel.innerHTML = [
      `<option value="">every server the fleet is in</option>`,
      ...guilds.map((g) => `<option value="${g.id}">${esc(guildLabel(g, guilds))}${g.operator ? "" : " · bot only"}</option>`),
    ].join("");
    sel.dataset.built = guilds.map((g) => g.id).join(",");
  }
  if (S.modGuild && !guilds.some((g) => g.id === S.modGuild)) S.modGuild = "";
  sel.value = S.modGuild || "";

  const bots = S.bots || [];
  // The first paint runs before loadModules has answered, so this set can still
  // be empty on boot. Never let that be a throw: a card grid is not worth a toast.
  const picked = S.modBots instanceof Set ? S.modBots : (S.modBots = new Set());
  $("mod-bots").innerHTML = bots.length
    ? bots.map((bot) => `
      <button class="mod-bot ${picked.has(bot.key) ? "on" : ""} ${bot.ok ? "" : "dead"}"
              data-mod-bot="${bot.key}"
              title="${esc(bot.name)}${bot.ok ? "" : " — token is dead"}">
        ${esc(bot.name)} <span style="opacity:.55">${esc(bot.key)}</span>
      </button>`).join("")
    : `<span class="mod-scope-note" style="margin:0">no bot tokens — add one in Fleet</span>`;

  const scope = S.modGuild ? guilds.find((g) => g.id === S.modGuild) : null;
  const live = bots.filter((bot) => picked.has(bot.key) && bot.ok).length;
  // textContent, not innerHTML: guildLabel returns the raw name.
  const note = bots.length
    ? `${picked.size} bot(s) picked · ${live} live · ${guildLabel(scope, guilds)}`
    : "Add a bot token in Fleet, then invite it to the server.";
  $("mod-scope-note").textContent = S.modDry ? `${note} · dry run` : note;
  $("mod-dry").classList.toggle("on", !!S.modDry);

  if (!S.modules.length) {
    grid.innerHTML = `<div class="empty">Reading the module catalogue…</div>`;
    return;
  }

  grid.innerHTML = S.modules.map((mod) => {
    const running = S.run.active && S.run.kind === mod.key;
    const values = S.modValues[mod.key] || {};
    const fields = (mod.fields || []).map((field) => {
      const value = values[field.key] != null ? values[field.key] : field.default;
      if (field.kind === "bool") {
        return `<label class="mod-field bool" title="${esc(field.help || "")}">
          <input type="checkbox" data-mod="${mod.key}" data-field="${field.key}"
                 ${value ? "checked" : ""}> ${esc(field.label)}</label>`;
      }
      const type = field.kind === "int" ? "number" : "text";
      const range = field.kind === "int" ? `min="${field.min}" max="${field.max}"` : "";
      return `<label class="mod-field" title="${esc(field.help || "")}">${esc(field.label)}
        <input class="field" type="${type}" ${range}
               data-mod="${mod.key}" data-field="${field.key}"
               value="${esc(value)}" title="${esc(field.help || "")}"></label>`;
    }).join("");
    return `
      <div class="mod-card ${running ? "running" : ""}" data-mod-card="${mod.key}">
        <div class="mod-head" title="${esc(mod.detail)}">
          <div class="mod-name">${esc(mod.name)}</div>
          <span class="mod-tag">${esc(mod.tag)}</span>
        </div>
        <div class="mod-sum" title="${esc(mod.detail)}">${esc(mod.summary)}</div>
        ${fields ? `<div class="mod-fields">${fields}</div>` : ""}
        <div class="mod-foot">
          <button class="mod-run" data-run="${mod.key}" ${S.run.active ? "disabled" : ""}>
            ${running ? "Running…" : "Run"}</button>
          <span class="mod-note">${mod.bounded ? "one pass" : "until stopped"}${mod.phases ? " · phases in Settings" : ""}</span>
        </div>
      </div>`;
  }).join("");

  $("mod-bots").querySelectorAll("[data-mod-bot]").forEach((el) =>
    el.addEventListener("click", () => {
      const key = el.dataset.modBot;
      if (picked.has(key)) picked.delete(key);
      else picked.add(key);
      renderModules();
    }));
  grid.querySelectorAll("[data-run]").forEach((el) =>
    el.addEventListener("click", () => runModule(el.dataset.run)));
  grid.querySelectorAll("[data-field]").forEach((el) =>
    el.addEventListener("input", () => {
      const key = el.dataset.mod;
      S.modValues[key] = S.modValues[key] || {};
      S.modValues[key][el.dataset.field] = el.type === "checkbox" ? el.checked : el.value;
    }));
}

function moduleValues(key) {
  const mod = S.modules.find((m) => m.key === key);
  if (!mod) return {};
  const values = {};
  document.querySelectorAll(`[data-mod="${key}"][data-field]`).forEach((el) => {
    const field = (mod.fields || []).find((f) => f.key === el.dataset.field);
    if (!field) return;
    values[field.key] = field.kind === "bool" ? el.checked : el.value;
  });
  return values;
}

function runModule(key) {
  const mod = S.modules.find((m) => m.key === key);
  if (!mod) return toast("unknown module", true);
  if (S.run.active) return toast("a run is already active — stop it first", true);
  const bots = [...(S.modBots instanceof Set ? S.modBots : [])];
  if (!bots.length) return toast("tick at least one bot", true);
  const guild = (S.guilds || []).find((g) => g.id === S.modGuild);
  const values = moduleValues(key);
  openModal({
    title: `Run ${mod.name}?`,
    body: mod.detail || mod.summary,
    kv: [
      `<div>target · <b>${esc(guildLabel(guild, S.guilds))}</b></div>`,
      `<div>bots · <b>${bots.join(", ")}</b></div>`,
      `<div>mode · <b>${S.modDry ? "dry run — plan only, nothing is sent" : "live"}</b></div>`,
      ...Object.entries(values).map(([k, v]) => `<div>${esc(k)} · <b>${esc(v)}</b></div>`),
    ].join(""),
    label: S.modDry ? `Dry run ${mod.name}` : `Run ${mod.name}`,
    go: () => dispatchModule(key, bots, guild ? guild.id : "", values),
  });
}

async function dispatchModule(key, bots, guild, values) {
  const res = await api("/api/module", {
    module: key, bots, guild, all: !guild, values, dry_run: !!S.modDry,
  });
  if (!res.ok) return toast(res.error || "module refused", true);
  toast(S.modDry ? `${res.module || key} planned — see the log` : `${res.module || key} started`);
  setTimeout(() => boot(), 500);
}

/* ------------------------------------------------------------ add bot token */
$("btn-add-bot").addEventListener("click", async () => {
  const input = $("bot-token");
  const token = input.value.trim();
  const note = $("addbot-note");
  if (!token) {
    note.hidden = false;
    note.innerHTML = `<span class="bad">paste a token first</span>`;
    return;
  }
  const btn = $("btn-add-bot");
  btn.disabled = true;
  note.hidden = false;
  note.textContent = "identifying…";
  try {
    const res = await api("/api/bots", { action: "add", token });
    input.value = "";
    note.innerHTML =
      `<span>added <b>${esc(res.name)}</b> · ${res.guilds} server(s) it is already in</span>` +
      (res.invite
        ? `<a href="${esc(res.invite)}" target="_blank" rel="noreferrer">Invite it to a server</a>`
        : "");
    toast(`${res.name} added`);
    await boot(true);
    await loadModules();
  } catch (err) {
    note.innerHTML = `<span class="bad">${esc(err.message)}</span>`;
    toast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

$("bot-token").addEventListener("keydown", (event) => {
  if (event.key === "Enter") $("btn-add-bot").click();
});

async function botAction(key, action) {
  try {
    const res = await api("/api/bots", { action, key });
    if (action === "invite") {
      window.open(res.url, "_blank");
      toast(`invite link for ${res.name} opened`);
      return;
    }
    if (action === "probe") {
      toast(res.ok
        ? `${res.name} · ${res.guilds} server(s), ${res.manageable} manageable`
        : `${res.name} · ${res.error || "token rejected"}`, !res.ok);
      return;
    }
    if (action === "remove") {
      toast(`${res.removed} removed`, true);
      await boot(true);
      await loadModules();
    }
  } catch (err) { toast(err.message, true); }
}

/* ----------------------------------------------------------- command box */
// One table for the palette and for exact Enter matches, so the thing a row
// describes is the thing the row runs.
const COMMANDS = {
  nuke: { desc: "One pass over the picked server with the whole fleet.", go: () => $("btn-nuke").click() },
  verify: { desc: "Ask Discord what is actually in the picked server.", go: () => $("btn-verify").click() },
  "verify all": { desc: "Read every server back, one at a time.", go: () => $("btn-verify-all").click() },
  auto: { desc: "Arm or stop the supervised loop.", go: () => $("btn-arm").click() },
  autopilot: { desc: "Alias for auto — the supervised loop.", go: () => $("btn-arm").click() },
  stop: { desc: "Kill the running child and its whole tree.", go: () => stopRun() },
  refresh: { desc: "Re-read the fleet and the config.", go: () => boot(true) },
  deploy: { desc: "Pick a server, pick the bots, send it.", go: () => show("deploy") },
  modules: { desc: "Every attack under its original name.", go: () => show("modules") },
  content: { desc: "Messages, media, and the webhook name.", go: () => show("content") },
  media: { desc: "Alias for content.", go: () => show("content") },
  fleet: { desc: "Bot tokens, their health, and the speed preset.", go: () => show("fleet") },
  log: { desc: "Show the live output ring.", go: () => show("log") },
  settings: { desc: "Accounts, phases, and counts.", go: () => show("settings") },
  clear: { desc: "Empty the log view.", go: () => $("btn-clear-log").click() },
  export: { desc: "Download the log as a file.", go: () => $("btn-export-log").click() },
};

// What Olivia types instead of the display name. A module is reachable by the
// name it shipped under, not just the label on the card.
const MODULE_ALIASES = {
  nuke: ["wipe", "rebuild"],
  super_nuke: ["super", "snuke", "supernuke", "multi"],
  loop: ["cycle", "repeat", "endless"],
  purge: ["total purge", "lockdown", "burn"],
  silent: ["ban", "mass ban", "banwave", "quiet"],
  chaos: ["god", "god role", "admin role"],
  dm: ["dms", "mass dm", "message"],
  webhook: ["hooks", "hook spam"],
  clean: ["leave", "exit", "footprint"],
  omega: ["pipeline", "full", "everything"],
};

// A module whose card has no summary would paint an empty palette row. The
// catalogue always carries one, and this keeps a stale payload from going blank.
const NO_SUMMARY = "Run this module with the current spec.";

function paletteEntries() {
  const out = [];
  for (const [name, cmd] of Object.entries(COMMANDS)) {
    out.push({ name, alias: "", desc: cmd.desc || NO_SUMMARY, kind: "command", go: cmd.go });
  }
  for (const mod of S.modules) {
    const name = mod.name.toLowerCase();
    // A module whose name is already a command is not repeated: "nuke" is the
    // Deploy path, and the card is one click away in Modules.
    if (COMMANDS[name]) continue;
    out.push({
      name,
      alias: [mod.key.replace(/_/g, " "), ...(MODULE_ALIASES[mod.key] || [])].join(" "),
      desc: mod.summary || NO_SUMMARY,
      kind: "module",
      go: () => { show("modules"); runModule(mod.key); },
    });
  }
  return out;
}

// Where the query hit decides the order. A name is what the operator is typing;
// a hit in help text is a fallback, never a winner - "pu" opened the command
// whose description contains "output" and put Total Purge second.
function paletteScore(entry, query) {
  const words = query.split(/\s+/).filter(Boolean);
  const name = entry.name.toLowerCase();
  const alias = String(entry.alias || "").toLowerCase();
  const hay = `${name} ${alias} ${String(entry.desc || "").toLowerCase()}`;
  if (!words.every((word) => hay.includes(word))) return Infinity;
  if (name === query) return 0;
  if (name.startsWith(query)) return 1;
  if (words.every((word) => name.includes(word))) return 2;
  if (words.every((word) => alias.includes(word))) return 3;
  return 4;
}

function renderPalette(query) {
  const menu = $("cmd-menu");
  const input = $("cmd");
  if (!query) return closePalette();
  const rows = paletteEntries()
    .map((entry, index) => ({ entry, index, score: paletteScore(entry, query) }))
    .filter((row) => row.score !== Infinity)
    // Ties keep catalogue order, so the list does not reshuffle per keystroke.
    .sort((a, b) => a.score - b.score || a.index - b.index)
    .slice(0, 14)
    .map((row) => row.entry);
  S.cmdRows = rows;
  if (S.cmdIndex >= rows.length) S.cmdIndex = rows.length - 1;
  menu.hidden = false;
  input.setAttribute("aria-expanded", "true");
  if (!rows.length) {
    S.cmdIndex = -1;
    menu.innerHTML = `<div class="cmd-empty">nothing matches “${esc(query)}” — Enter sends it as a rough spec</div>`;
    return;
  }
  menu.innerHTML = rows.map((entry, index) => `
    <div class="cmd-row ${index === S.cmdIndex ? "active" : ""}" data-cmd-row="${index}" role="option">
      <span class="c-name">${esc(entry.name)}</span>
      <span class="c-desc">${esc(entry.desc)}</span>
      <span class="c-kind">${entry.kind}</span>
    </div>`).join("");
  menu.querySelectorAll("[data-cmd-row]").forEach((el) =>
    el.addEventListener("mousedown", (event) => {
      // mousedown, not click: the input would blur first and the row would be
      // gone by the time the click landed.
      event.preventDefault();
      pickPalette(Number(el.dataset.cmdRow));
    }));
}

function closePalette() {
  const menu = $("cmd-menu");
  if (!menu.hidden) menu.hidden = true;
  S.cmdRows = [];
  S.cmdIndex = -1;
  $("cmd").setAttribute("aria-expanded", "false");
}

function pickPalette(index) {
  const entry = S.cmdRows[index];
  const input = $("cmd");
  closePalette();
  input.value = "";
  if (entry) entry.go();
}

$("cmd").addEventListener("input", (event) => {
  S.cmdIndex = -1;
  renderPalette(event.target.value.trim().toLowerCase());
});

$("cmd").addEventListener("blur", () => setTimeout(closePalette, 140));

$("cmd").addEventListener("keydown", async (event) => {
  const open = !$("cmd-menu").hidden;
  if (open && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
    event.preventDefault();
    const count = S.cmdRows.length;
    if (!count) return;
    S.cmdIndex = event.key === "ArrowDown"
      ? (S.cmdIndex + 1) % count
      : (S.cmdIndex <= 0 ? count - 1 : S.cmdIndex - 1);
    renderPalette(event.target.value.trim().toLowerCase());
    return;
  }
  if (open && event.key === "Tab" && S.cmdRows.length) {
    event.preventDefault();
    const entry = S.cmdRows[Math.max(0, S.cmdIndex)];
    if (entry) event.target.value = entry.name;
    return;
  }
  if (event.key === "Escape") { closePalette(); return; }
  if (event.key !== "Enter") return;

  if (open && S.cmdIndex >= 0 && S.cmdRows[S.cmdIndex]) {
    event.preventDefault();
    pickPalette(S.cmdIndex);
    return;
  }
  const text = event.target.value.trim();
  if (!text) return;
  event.target.value = "";
  closePalette();
  const raw = text.toLowerCase();
  const hit = COMMANDS[raw];
  if (hit) { hit.go(); return; }
  if (raw.startsWith("filter ")) {
    S.logFilter = raw.slice(7);
    $("log-search").value = S.logFilter;
    rebuildLog();
    show("log");
    return;
  }
  // Anything that is not a known command is a rough idea. Rewrite it into a
  // real spec first, show it, and only then execute.
  try {
    const res = await api("/api/spec", { text });
    openSpec(res.spec);
  } catch (err) { toast(err.message, true); }
});

/* ---------------------------------------------------------------- start */
window.addEventListener("DOMContentLoaded", async () => {
  setConn("busy", "loading");
  await boot();
  connectStream();
  setInterval(() => {
    if (S.run.active) {
      S.run.elapsed = (Date.now() / 1000) - S.run.started;
      renderEngine();
      renderActionBar();
    }
    if (S.sup) {
      if (S.sup.retry_in > 0) S.sup.retry_in = Math.max(0, S.sup.retry_in - 1);
      renderPulse();
      renderAuto();
    }
  }, 1000);
});
