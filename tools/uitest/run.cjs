#!/usr/bin/env node
/**
 * run — drive the real Nukecord UI in the operator's real Brave and assert what
 * it did. The mock is the backend; this file is the user's hands.
 *
 *   node tools/uitest/run.cjs
 *
 * Needs Brave on --remote-debugging-port=9333 (tools/brave-bridge/ensure-cdp.cjs
 * guarantees that). The test tab lives on a fixed port and is reused between
 * runs — one Nukecord window, navigated fresh — so a long session does not
 * leave a trail of dead localhost tabs behind it. Whatever the operator had
 * open is untouched.
 *
 * What this proves that the Python suites cannot: app.js wires up, adopts a
 * clamped echo, sends the body the button was supposed to send, and throws no
 * console errors while doing it.
 */
const d = require("../brave-bridge/cdp-driver.cjs");
const mock = require("./mock.cjs");

const DEBUG_PORT = Number(process.env.BRAVE_DEBUG_PORT || 9333);
const checks = [];

function check(name, ok, detail = "") {
  checks.push({ name, ok: Boolean(ok), detail: String(detail) });
  const mark = ok ? "ok  " : "FAIL";
  console.log(`  ${mark} ${name}${detail ? " — " + detail : ""}`);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// A toast lives ~2.6 s, but the paint can land a frame or three after the click
// that caused it. Poll instead of guessing, so the check tests the behaviour
// rather than the scheduler.
async function waitForCount(selector, minimum = 1, timeoutMs = 1500) {
  const deadline = Date.now() + timeoutMs;
  let seen = 0;
  while (Date.now() < deadline) {
    seen = await d.evaluate(`document.querySelectorAll(${JSON.stringify(selector)}).length`);
    if (seen >= minimum) return seen;
    await sleep(100);
  }
  return seen;
}

// A toast is a 2.6 s DOM node, so asserting on the live node set makes the test
// race the dismissal timer — one slow read-back and the toast is gone before the
// check runs. Record every toast that ever appeared instead; the page installs
// the observer at boot (see `installToastLog`), and each assertion reads the log.
async function toastLog() {
  return (await d.evaluate("window.__toastLog || []")) || [];
}

async function installToastLog() {
  return d.evaluate(`(() => {
    window.__toastLog = [];
    const host = document.getElementById("toasts");
    if (!host) return { installed: false };
    new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (node.nodeType === 1 && node.classList.contains("toast")) {
            window.__toastLog.push(node.textContent);
          }
        }
      }
    }).observe(host, { childList: true });
    return { installed: true };
  })()`);
}

async function recordedFor(route) {
  const res = await fetch(`${mockUrl}/api/_rec`);
  const { rows } = await res.json();
  return rows.filter((row) => row.route === route);
}

let mockUrl = "";

function value(selector) {
  return d.evaluate(`document.querySelector(${JSON.stringify(selector)})?.value`);
}

function count(selector) {
  return d.evaluate(`document.querySelectorAll(${JSON.stringify(selector)}).length`);
}

function textOf(selector) {
  return d.evaluate(`(document.querySelector(${JSON.stringify(selector)})?.textContent || "").trim()`);
}

async function showView(view) {
  await d.click({ selector: `.nav-item[data-view="${view}"]` });
  // The view slides 6px while it fades in. A click dispatched mid-transition
  // lands where the element was, not where it is, and misses. Wait for the
  // animation to settle instead of guessing a sleep length.
  for (let i = 0; i < 40; i++) {
    const settled = await d.evaluate(`(() => {
      const el = document.getElementById("view-${view}");
      if (!el || !el.classList.contains("enter")) return false;
      const style = getComputedStyle(el);
      return style.opacity === "1" && style.transform === "none";
    })()`);
    if (settled) break;
    await sleep(25);
  }
  await sleep(60);
  return d.evaluate(`document.getElementById("view-${view}").classList.contains("enter")`);
}

async function main() {
  // A fixed port keeps the tab's origin stable between runs, which is what
  // makes reuse possible: one Nukecord test tab, navigated fresh each pass,
  // instead of a new window per run. Ephemeral only if the port is taken.
  const wantedPort = Number(process.env.UITEST_PORT || 8877);
  let started;
  try {
    started = await mock.start(wantedPort);
  } catch {
    started = await mock.start(0);
  }
  const { server, url, port } = started;
  mockUrl = url.replace(/\/+$/, "");
  console.log(`mock: ${mockUrl}`);

  const pruned = await d.pruneDead();
  if (pruned.closed) console.log(`closed ${pruned.closed} dead localhost tab(s)`);
  // A tab can survive a crashed run with a live CDP session and eat every
  // Input.* event while Runtime.evaluate keeps answering. Start from a clean
  // renderer so a click that reports success actually reached the page.
  const stale = await d.closeOrigin(url.replace(/\/+$/, ""));
  if (stale.closed) console.log(`closed ${stale.closed} stale test tab(s)`);

  const tab = await d.open(url, { reuse: true });
  console.log(`tab: ${tab.id} (${tab.reused ? "reused" : "new"})`);  await d.consoleLogs({ clear: true });
  await d.wait({ selector: ".server-card", state: "visible", timeoutMs: 20000 });
  await installToastLog();
  await sleep(300);

  console.log("\n=== boot ===");
  check("page title", (await d.evaluate("document.title")) === "Nukecord", await d.evaluate("document.title"));
  check("connection chip goes live", (await textOf("#conn-text")) === "connected", await textOf("#conn-text"));
  check("no toast on a clean boot", (await count(".toast")) === 0, String(await count(".toast")));
  check("fleet badge reads 4/4", (await textOf("#nav-fleet")) === "4/4", await textOf("#nav-fleet"));
  check("deploy badge counts the servers", (await textOf("#nav-deploy")) === "2", await textOf("#nav-deploy"));
  check("two server cards", (await count(".server-card")) === 2, String(await count(".server-card")));
  check("four bot cards", (await count(".bot-card")) === 4, String(await count(".bot-card")));
  check("engine rail is idle", (await textOf("#rail-engine")) === "idle", await textOf("#rail-engine"));
  check("account chip shows the operator label",
    (await textOf("#acct-name")) === "vuumm", await textOf("#acct-name"));
  check("the rail names the keys", /n nuke/.test(await textOf(".rail-keys")),
    await textOf(".rail-keys"));

  console.log("\n=== the action bar knows what is selected ===");
  const note = await textOf("#action-note");
  check("note names the picked server", note.includes("bot(s) selected"), note);
  check("nuke is enabled", (await d.evaluate('!document.getElementById("btn-nuke").disabled')) === true);

  console.log("\n=== verify: the button asks Discord and shows the answer ===");
  const pickedGuild = await d.evaluate(
    'document.querySelector(".server-card.picked")?.dataset.guild || ""');
  check("a server is picked at boot", Boolean(pickedGuild), pickedGuild);
  check("verify is enabled with a server picked",
    (await d.evaluate('!document.getElementById("btn-verify").disabled')) === true);
  check("no verify note before the first read-back",
    (await d.evaluate('document.getElementById("verify-note").hidden')) === true);
  check("every card starts unverified",
    (await d.evaluate('[...document.querySelectorAll(".server-card .server-verify")]'
      + '.every((el) => el.textContent === "unverified")')) === true,
    await d.evaluate('[...document.querySelectorAll(".server-card .server-verify")].map((el) => el.textContent).join(",")'));
  await d.click({ selector: "#btn-verify" });
  await sleep(900);
  const verifyNote = await textOf("#verify-note");
  check("the note reports the read-back", /channels/.test(verifyNote) && /roles/.test(verifyNote), verifyNote);
  check("the note is marked ok",
    (await d.evaluate('document.getElementById("verify-note").classList.contains("ok")')) === true);
  check("the note includes the ping verdict", /ok$/.test(verifyNote), verifyNote);
  const badge = await d.evaluate(
    `(() => {
      const card = document.querySelector('.server-card[data-guild="${pickedGuild}"] .server-verify');
      return card ? { text: card.textContent, cls: card.className, title: card.title } : null;
    })()`);
  check("the card it read now carries a badge", Boolean(badge), JSON.stringify(badge));
  check("the badge says how many channels and that it is ok",
    /\d+ ch · ok$/.test(badge?.text || ""), badge?.text);
  check("the badge is green", /(^| )ok( |$)/.test(badge?.cls || ""), badge?.cls);
  check("the badge tooltip is the full line", /channels/.test(badge?.title || ""), badge?.title);
  check("the other card is still unverified",
    (await d.evaluate('document.querySelectorAll(".server-card .server-verify:not(.ok)").length')) === 1,
    String(await d.evaluate('document.querySelectorAll(".server-card .server-verify:not(.ok)").length')));
  const verifies = await recordedFor("/api/verify");
  check("exactly one verify was sent", verifies.length === 1, String(verifies.length));
  check("it asked about the picked server",
    verifies[0]?.body.guild === pickedGuild, `${verifies[0]?.body.guild} vs ${pickedGuild}`);
  check("manual verify makes no claim about the budget",
    verifies[0]?.body.expect_channels === undefined, JSON.stringify(verifies[0]?.body || {}));
  const verifyToasts = await toastLog();
  check("a toast confirms the read-back", verifyToasts.length >= 1, JSON.stringify(verifyToasts));

  console.log("\n=== verify all: every server gets read, one call ===");
  check("the sweep button is enabled",
    (await d.evaluate('!document.getElementById("btn-verify-all").disabled')) === true);
  await d.click({ selector: "#btn-verify-all" });
  await sleep(900);
  const sweeps = await recordedFor("/api/verify_all");
  check("one sweep was sent", sweeps.length === 1, String(sweeps.length));
  const wanted = await d.evaluate('[...document.querySelectorAll(".server-card")].map((c) => c.dataset.guild)');
  check("it named every server on the panel",
    JSON.stringify(sweeps[0]?.body.guilds) === JSON.stringify(wanted),
    `${JSON.stringify(sweeps[0]?.body.guilds)} vs ${JSON.stringify(wanted)}`);
  check("both cards are now verified",
    (await d.evaluate('document.querySelectorAll(".server-card .server-verify.ok").length')) === 2,
    String(await d.evaluate('document.querySelectorAll(".server-card .server-verify.ok").length')));
  const sweepToasts = await toastLog();
  check("the toast counts the sweep", sweepToasts.some((t) => /2\/2 servers read back · all ok/.test(t)),
    JSON.stringify(sweepToasts));

  console.log("\n=== export: the whole ring comes back as a file ===");
  check("the export button is in the log tools",
    (await count("#btn-export-log")) === 1, String(await count("#btn-export-log")));
  const exported = await fetch(`${mockUrl}/api/log/export`);
  check("it is served as plain text",
    (exported.headers.get("content-type") || "").startsWith("text/plain"),
    exported.headers.get("content-type") || "");
  check("it is an attachment",
    (exported.headers.get("content-disposition") || "").includes("attachment"),
    exported.headers.get("content-disposition") || "");
  check("the body is the log", (await exported.text()).includes("[NUKE] exited code=0"));

  console.log("\n=== history: recent runs render from state ===");
  check("autopilot view opens", await showView("autopilot"));
  check("two runs are listed", (await count(".run-row:not(.head)")) === 2,
    String(await count(".run-row:not(.head)")));
  const firstRun = await d.evaluate('document.querySelectorAll(".run-row:not(.head)")[0].textContent');
  const secondRun = await d.evaluate('document.querySelectorAll(".run-row:not(.head)")[1].textContent');
  check("the newest run is first",
    firstRun.includes("1574582874718609468") && secondRun.includes("guild 1"),
    `${firstRun} | ${secondRun}`);
  check("a clean run is marked ok", (await count(".run-row .ok")) === 1,
    String(await count(".run-row .ok")));
  check("a failed run is marked bad", (await count(".run-row .bad")) === 1,
    String(await count(".run-row .bad")));

  console.log("\n=== history: a row opens and says what it ran ===");
  check("no detail is open yet", (await count(".run-detail")) === 0,
    String(await count(".run-detail")));
  await d.click({ selector: ".run-row:not(.head)" });
  await sleep(250);
  check("clicking a row opens one detail", (await count(".run-detail")) === 1,
    String(await count(".run-detail")));
  const detail = await d.evaluate('document.querySelector(".run-detail").textContent');
  check("the detail carries the full argv",
    /nuke_fleet\.py --bots b1,b2 --guilds 1574582874718609468/.test(detail), detail);
  check("the detail carries the verdict", /46 channels/.test(detail), detail);
  check("the detail carries the numbers",
    /46 channels · 48 roles · 45 topics · 6 members · 230 pings sampled/.test(detail), detail);
  check("the detail names the guild and the id",
    /1574582874718609468/.test(detail) && /fixture-a/.test(detail), detail);
  check("the row under it did not move", (await count(".run-row:not(.head)")) === 2,
    String(await count(".run-row:not(.head)")));
  await d.click({ selector: ".run-row:not(.head)" });
  await sleep(250);
  check("clicking again closes it", (await count(".run-detail")) === 0,
    String(await count(".run-detail")));
  await d.click({ selector: ".run-row:not(.head)" });
  await sleep(200);
  await d.press("Escape");
  await sleep(250);
  check("escape closes the detail", (await count(".run-detail")) === 0,
    String(await count(".run-detail")));

  console.log("\n=== settings: the HTML ceiling matches the API ceiling ===");
  check("channels input caps at 500",
    (await d.evaluate('document.getElementById("cfg-channels").max')) === "500");
  check("messages input caps at 100",
    (await d.evaluate('document.getElementById("cfg-messages").max')) === "100");
  check("concurrency input caps at 40",
    (await d.evaluate('document.getElementById("cfg-conc").max')) === "40");

  console.log("\n=== settings: a value past the ceiling is clamped back into the field ===");
  check("settings view opens", await showView("settings"));
  check("field shows the live config", (await value("#cfg-channels")) === "20", await value("#cfg-channels"));
  await d.type({ selector: "#cfg-channels" }, "9000");
  await d.type({ selector: "#cfg-messages" }, "500");
  await d.type({ selector: "#cfg-conc" }, "999");
  await d.click({ selector: "#btn-save-cfg" });
  await sleep(900);
  check("channels field shows the echo, not 9000", (await value("#cfg-channels")) === "500", await value("#cfg-channels"));
  check("messages field shows the echo", (await value("#cfg-messages")) === "100", await value("#cfg-messages"));
  check("concurrency field shows the echo", (await value("#cfg-conc")) === "40", await value("#cfg-conc"));
  const saveToasts = await toastLog();
  check("a toast confirms the save", saveToasts.length >= 1, JSON.stringify(saveToasts));
  const settingsPosts = await recordedFor("/api/settings");
  check("the raw number was what got sent",
    settingsPosts.length > 0 && settingsPosts[settingsPosts.length - 1].body.channels === 9000,
    JSON.stringify(settingsPosts[settingsPosts.length - 1]?.body || {}));

  console.log("\n=== fleet: a preset writes the budget and remembers the pick ===");
  check("fleet view opens", await showView("fleet"));
  check("four presets rendered", (await count(".preset")) === 4, String(await count(".preset")));
  await d.click({ selector: '.preset[data-preset="safe"]' });
  await sleep(400);
  check("the preset is highlighted", (await count('.preset[data-preset="safe"].picked')) === 1);
  const presetPosts = await recordedFor("/api/settings");
  const lastPreset = presetPosts[presetPosts.length - 1]?.body || {};
  check("preset sent 60 channels", lastPreset.channels === 60, JSON.stringify(lastPreset));
  check("preset sent 3 messages", lastPreset.messages_per_channel === 3, JSON.stringify(lastPreset));
  const panelPosts = await recordedFor("/api/panel");
  const presetPanel = panelPosts.filter((row) => row.body.preset).slice(-1)[0];
  check("the pick is persisted", presetPanel?.body.preset === "safe", JSON.stringify(presetPanel?.body || {}));

  console.log("\n=== dry run: the switch is real and the spec says so ===");
  check("deploy view opens", await showView("deploy"));
  check("a dry run is off by default",
    (await d.evaluate('document.getElementById("tg-dry").classList.contains("on")')) === false);
  await d.click({ selector: "#tg-dry" });
  await sleep(600);
  check("the switch lights up",
    (await d.evaluate('document.getElementById("tg-dry").classList.contains("on")')) === true);
  const dryPanel = (await recordedFor("/api/panel")).slice(-1)[0]?.body || {};
  check("the pick is persisted", dryPanel.dry_run === true, JSON.stringify(dryPanel));
  check("nuke still reads Nuke",
    (await textOf("#btn-nuke")) === "Nuke", await textOf("#btn-nuke"));

  console.log("\n=== deploy: the nuke button opens the spec, and Send it sends it ===");
  await showView("deploy");
  await sleep(200);
  const guildId = await d.evaluate('document.querySelectorAll(".server-card")[1].dataset.guild');
  await d.click({ selector: '.server-card:nth-of-type(2)' });
  await sleep(300);
  check("the clicked server is picked",
    (await count(".server-card.picked")) === 1, String(await count(".server-card.picked")));
  // Regression: the toast host sits exactly on top of this button. It must not
  // swallow the click for the 2.8s a toast lives.
  check("a toast is on screen for the click", (await count(".toast")) >= 1, String(await count(".toast")));
  await d.click({ selector: "#btn-nuke" });
  await sleep(400);
  check("the modal opened", (await d.evaluate('document.getElementById("modal").classList.contains("show")')) === true);
  const modalTitle = await textOf("#modal-title");
  check("the modal is a dry-run spec", modalTitle.includes("dry run"), modalTitle);
  const modalBody = await textOf("#modal-body");
  check("the body says nothing reaches Discord", /DRY RUN/.test(modalBody), modalBody);
  const modalKv = await textOf("#modal-kv");
  check("the kv block carries the ping budget", /pings/i.test(modalKv), modalKv.replace(/\s+/g, " ").slice(0, 110));
  await d.click({ selector: "#modal-go" });
  await sleep(1100);
  const nukes = await recordedFor("/api/nuke");
  check("exactly one nuke was sent", nukes.length === 1, String(nukes.length));
  const nukeBody = nukes[0]?.body || {};
  check("all four bots went with it", Array.isArray(nukeBody.bots) && nukeBody.bots.length === 4,
    JSON.stringify(nukeBody.bots));
  check("the picked server is the target", nukeBody.guild === guildId, `${nukeBody.guild} vs ${guildId}`);
  check("it is not a nuke-all", nukeBody.all === false, String(nukeBody.all));
  check("the dry run flag was sent", nukeBody.dry_run === true, String(nukeBody.dry_run));
  check("the view switches to the log", (await d.evaluate('document.getElementById("view-log").classList.contains("enter")')) === true);

  console.log("\n=== the command line ===");
  // The command box and the log are the two places text gets read and written
  // all day, so they get real estate: a 46px input and a 13px/1.8 log.
  const cmdHeight = Number(await d.evaluate('document.querySelector(".cmd").getBoundingClientRect().height'));
  check("the command box is at least 44px tall", cmdHeight >= 44, String(cmdHeight));
  const logFont = await d.evaluate('getComputedStyle(document.querySelector(".log-body")).fontSize');
  check("the log reads at 13px or better", parseFloat(logFont) >= 13, String(logFont));
  const logHeight = Number(await d.evaluate('document.querySelector(".log-body").getBoundingClientRect().height'));
  check("the log body gets at least 300px of height", logHeight >= 300, String(logHeight));
  const areaMin = await d.evaluate('getComputedStyle(document.querySelector("#content-channel-msgs")).minHeight');
  check("message boxes are at least 140px tall", parseFloat(areaMin) >= 140, String(areaMin));
  await d.click({ selector: "#cmd" });
  await d.type({ selector: "#cmd" }, "log", { submit: true });
  await sleep(400);
  check("the log command lands on the log view",
    (await d.evaluate('document.getElementById("view-log").classList.contains("enter")')) === true);
  await d.click({ selector: "#cmd" });
  await d.type({ selector: "#cmd" }, "settings", { submit: true });
  await sleep(400);
  check("the settings command lands on settings",
    (await d.evaluate('document.getElementById("view-settings").classList.contains("enter")')) === true);

  console.log("\n=== keyboard: navigation, the command box, and escape ===");
  await showView("deploy");
  const KEYMAP = { 1: "deploy", 2: "content", 3: "fleet", 4: "autopilot", 5: "log", 6: "settings" };
  for (const [key, view] of Object.entries(KEYMAP)) {
    await d.press(key);
    await sleep(150);
    check(`${key} goes to ${view}`,
      (await d.evaluate(`document.getElementById("view-${view}").classList.contains("enter")`)) === true);
  }
  await showView("log");
  await d.press("/");
  await sleep(150);
  check("slash puts the caret in the command box",
    (await d.evaluate("document.activeElement.id")) === "cmd");
  await d.press("4");
  await sleep(200);
  check("a digit typed into the box does not navigate",
    (await d.evaluate('document.getElementById("view-log").classList.contains("enter")')) === true);
  await d.evaluate("document.activeElement.blur()");
  await sleep(100);

  await showView("deploy");
  const openGuild = await d.evaluate('document.querySelector(".server-card").dataset.guild');
  await d.click({ selector: '.server-card[data-guild="' + openGuild + '"]' });
  await sleep(250);
  await d.press("n");
  await sleep(350);
  check("n opens the nuke spec",
    (await d.evaluate('document.getElementById("modal").classList.contains("show")')) === true);
  await d.press("Escape");
  await sleep(250);
  check("escape closes it",
    (await d.evaluate('document.getElementById("modal").classList.contains("show")')) === false);

  console.log("\n=== content: the words, the files, the hook name ===");
  check("content view opens", (await showView("content")) === true);
  const channelMsgs = await value("#content-channel-msgs");
  check("the channel pool is loaded into the box",
    channelMsgs.split("\n").filter(Boolean).length === 2, JSON.stringify(channelMsgs));
  check("the webhook pool is loaded into the box",
    (await value("#content-webhook-msgs")).includes("webhook from ollie"), await value("#content-webhook-msgs"));
  check("the box counts its lines", (await textOf("#content-channel-count")) === "2",
    await textOf("#content-channel-count"));
  check("the nav badge counts the media refs", (await textOf("#nav-content")) === "1",
    await textOf("#nav-content"));
  check("the attach knob came from the fixture", (await value("#content-attach-every")) === "3",
    await value("#content-attach-every"));
  check("the knob explains itself",
    /every 3 sends/.test(await textOf("#content-attach-hint")), await textOf("#content-attach-hint"));
  check("one pooled chip plus one spare on disk", (await count(".media-chip")) === 2,
    String(await count(".media-chip")));
  check("the spare is one click from the pool", (await count(".media-chip.spare [data-add]")) === 1,
    String(await count(".media-chip.spare [data-add]")));

  const brandName = await value("#brand-name");
  check("the brand name came from the config", brandName === "fixture-guild", brandName);
  const brandDesc = await value("#brand-description");
  check("the about text came from the config", brandDesc === "fixture about text", brandDesc);
  check("the icon path came from the config",
    (await value("#brand-icon")) === "C:/fixtures/icon.png", await value("#brand-icon"));
  check("the banner path came from the config",
    (await value("#brand-banner")) === "C:/fixtures/banner.jpg", await value("#brand-banner"));
  check("an empty splash stays empty", (await value("#brand-splash")) === "", await value("#brand-splash"));
  await d.click({ selector: "#brand-name" });
  await d.type({ selector: "#brand-name" }, "branded", { clear: true });
  await d.click({ selector: "#btn-content-save" });
  await sleep(500);
  const brandWrite = (await recordedFor("/api/content"))
    .filter((row) => row.body && row.body.brand).pop();
  check("save sends the brand block", Boolean(brandWrite), JSON.stringify(brandWrite?.body?.brand));
  check("the brand name rides the save", brandWrite?.body?.brand?.server_name === "branded",
    String(brandWrite?.body?.brand?.server_name));
  check("the image paths ride the save",
    brandWrite?.body?.brand?.server_icon_path === "C:/fixtures/icon.png"
    && brandWrite?.body?.brand?.server_banner_path === "C:/fixtures/banner.jpg",
    JSON.stringify(brandWrite?.body?.brand));

  await d.click({ selector: "#btn-brand-apply" });
  await sleep(900);
  const brandCalls = await recordedFor("/api/brand");
  check("apply asks the server to push the brand", brandCalls.length === 1,
    JSON.stringify(brandCalls.map((row) => row.body)));
  check("apply names the picked server",
    brandCalls[0]?.body?.guild === pickedGuild, String(brandCalls[0]?.body?.guild));
  const brandStatus = await textOf("#brand-status");
  check("apply reports what stuck", /landed/.test(brandStatus), brandStatus);
  check("apply names the gated fields", /needs boosts/.test(brandStatus), brandStatus);
  check("the apply button came back", (await textOf("#btn-brand-apply")) === "Apply now",
    await textOf("#btn-brand-apply"));

  await d.click({ selector: "#btn-brand-pull" });
  await sleep(900);
  const pullCalls = (await recordedFor("/api/brand")).filter((row) => row.body?.pull);
  check("pull reads the picked server", pullCalls.length === 1, JSON.stringify(pullCalls.map((row) => row.body)));
  check("pull names the server it read", pullCalls[0]?.body?.guild === pickedGuild,
    String(pullCalls[0]?.body?.guild));
  check("pull fills the name with what the server holds", (await value("#brand-name")) === "Mock Guild",
    await value("#brand-name"));
  check("pull fills the about text", (await value("#brand-description")) === "live about text",
    await value("#brand-description"));
  const pullStatus = await textOf("#brand-status");
  check("pull says which images are live", /live: icon/.test(pullStatus), pullStatus);
  check("pull leaves the local paths alone",
    (await value("#brand-icon")) === "C:/fixtures/icon.png", await value("#brand-icon"));
  const pullSave = (await recordedFor("/api/content"))
    .filter((row) => row.body && row.body.brand).pop();
  check("the pulled values are saved, not just shown",
    pullSave?.body?.brand?.server_name === "Mock Guild", JSON.stringify(pullSave?.body?.brand));
  check("the pull button came back", (await textOf("#btn-brand-pull")) === "Pull from Discord",
    await textOf("#btn-brand-pull"));

  await sleep(400);
  check("every chip wears a thumb", (await count(".media-thumb")) === (await count(".media-chip")),
    `${await count(".media-thumb")} vs ${await count(".media-chip")}`);
  const thumbSrc = await d.evaluate(
    'document.querySelector(\'.media-chip[data-ref="captured.png"] .media-thumb img\')?.getAttribute("src") || ""');
  check("a local file loads its thumb through the server",
    thumbSrc === "/api/media/raw?name=captured.png", thumbSrc);
  const rawPulls = await recordedFor("/api/media/raw");
  check("the server was asked for those bytes",
    rawPulls.some((row) => row.body && row.body.name === "captured.png"),
    JSON.stringify(rawPulls.map((row) => row.body)));

  await d.click({ selector: "#content-channel-msgs" });
  await d.type({ selector: "#content-channel-msgs" },
    "@everyone alpha {i}\n@here beta {i}\n\n", { clear: true });
  await d.click({ selector: "#content-webhook-name" });
  await d.type({ selector: "#content-webhook-name" }, "hook-{rand}", { clear: true });
  await d.click({ selector: "#content-webhook-avatar" });
  await d.type({ selector: "#content-webhook-avatar" }, "https://cdn.test/hook.png", { clear: true });
  await d.click({ selector: "#btn-content-save" });
  await sleep(500);
  const contentWrites = await recordedFor("/api/content");
  const savedPool = contentWrites[contentWrites.length - 1]?.body || {};
  check("save sends the pool as an array, blank lines dropped",
    JSON.stringify(savedPool.channel_messages) === JSON.stringify(["@everyone alpha {i}", "@here beta {i}"]),
    JSON.stringify(savedPool.channel_messages));
  check("save sends the webhook name", savedPool.webhook_name === "hook-{rand}",
    String(savedPool.webhook_name));
  check("save sends the webhook avatar", savedPool.webhook_avatar === "https://cdn.test/hook.png",
    String(savedPool.webhook_avatar));
  // The default leaves branding alone (0). Switching it asks the server to keep
  // whatever name and icon the guild already has during runs.
  check("branding is left alone by default", savedPool.keep_branding === false,
    String(savedPool.keep_branding));
  check("the box count follows the save", (await textOf("#content-channel-count")) === "2",
    await textOf("#content-channel-count"));
  check("a toast confirms the save",
    (await waitForCount(".toast")) >= 1, String(await count(".toast")));
  const picked = await d.evaluate(`(() => {
    const el = document.querySelector("#brand-keep");
    if (!el) return "missing";
    el.value = "1";
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return el.value;
  })()`);
  check("the branding select can read 1", picked === "1", String(picked));
  await d.click({ selector: "#btn-content-save" });
  await sleep(500);
  const keptWrite = (await recordedFor("/api/content")).pop()?.body || {};
  check("keeping branding is saved", keptWrite.keep_branding === true,
    String(keptWrite.keep_branding));
  check("the select keeps the saved value", (await d.evaluate('document.querySelector("#brand-keep").value')) === "1",
    await d.evaluate('document.querySelector("#brand-keep").value'));

  await d.click({ selector: "#content-attach-every" });
  await d.type({ selector: "#content-attach-every" }, "5", { clear: true });
  await d.press("Tab");
  await sleep(500);
  const knobWrites = (await recordedFor("/api/content")).filter((row) => "attach_every" in (row.body || {}));
  check("the attach knob writes on its own", knobWrites.length >= 1, String(knobWrites.length));
  check("it wrote the typed value",
    knobWrites[knobWrites.length - 1]?.body.attach_every === 5,
    JSON.stringify(knobWrites[knobWrites.length - 1]?.body));
  check("the hint follows the new knob",
    /every 5 sends/.test(await textOf("#content-attach-hint")), await textOf("#content-attach-hint"));

  console.log("\n=== content: media ===");
  const beforeChips = await count(".media-chip");
  await d.click({ selector: "#media-url" });
  await d.type({ selector: "#media-url" }, "https://example.test/pic%20one.png", { clear: true });
  await d.click({ selector: "#btn-media-url" });
  await sleep(500);
  const urlWrites = (await recordedFor("/api/content")).filter((row) => "media" in (row.body || {}));
  const urlRefs = urlWrites[urlWrites.length - 1]?.body.media || [];
  check("the url joined the pool", urlRefs.includes("https://example.test/pic%20one.png"),
    JSON.stringify(urlRefs));
  check("the url chip rendered", (await count(".media-chip.remote")) === 1,
    String(await count(".media-chip.remote")));
  check("the input cleared after adding", (await value("#media-url")) === "", await value("#media-url"));
  check("the chip count grew", (await count(".media-chip")) === beforeChips + 1,
    `${await count(".media-chip")} vs ${beforeChips + 1}`);

  console.log("\n=== content: grab a remote file onto disk ===");
  await d.click({ selector: "#media-url" });
  await d.type({ selector: "#media-url" }, "https://example.test/grab/cool.png", { clear: true });
  await d.click({ selector: "#btn-media-fetch" });
  await sleep(900);
  const grabs = await recordedFor("/api/media/fetch");
  check("grab asks the server to download it", grabs.length === 1,
    JSON.stringify(grabs.map((row) => row.body)));
  check("it sends the URL as a list",
    JSON.stringify(grabs[0]?.body?.urls) === JSON.stringify(["https://example.test/grab/cool.png"]),
    JSON.stringify(grabs[0]?.body));
  check("the grabbed file became a chip", (await count('.media-chip[data-ref="cool.png"]')) === 1,
    String(await count('.media-chip[data-ref="cool.png"]')));
  check("the grabbed file joined the pool",
    ((await recordedFor("/api/content")).filter((row) => "media" in (row.body || {})).pop()?.body.media || [])
      .includes("cool.png"),
    JSON.stringify((await recordedFor("/api/content")).filter((row) => "media" in (row.body || {})).pop()?.body.media));
  check("the box cleared after the grab", (await value("#media-url")) === "", await value("#media-url"));

  console.log("\n=== content: one live message, no nuke ===");
  await d.click({ selector: "#btn-content-preview" });
  await sleep(900);
  const previews = await recordedFor("/api/preview");
  check("send test asks the server for one message", previews.length === 1,
    JSON.stringify(previews.map((row) => row.body)));
  check("the note names where it landed",
    (await textOf("#content-note")).startsWith("sent to #general"), await textOf("#content-note"));
  check("the button came back", (await textOf("#btn-content-preview")) === "Send test",
    await textOf("#btn-content-preview"));
  check("the preview ran with the current pool on disk",
    (await recordedFor("/api/content")).filter((row) => "channel_messages" in (row.body || {})).length >= 2,
    String((await recordedFor("/api/content")).length));

  const fixture = require("node:path").join(__dirname, "fixtures", "sample.png");
  const uploaded = await d.upload({ selector: "#media-file", files: [fixture] });
  check("the picker took the file", uploaded.count === 1, JSON.stringify(uploaded.attached));
  await sleep(900);
  const mediaWrites = await recordedFor("/api/media");
  const lastUpload = mediaWrites.filter((row) => row.body && row.body.name).pop();
  check("the bytes went to the server",
    lastUpload && lastUpload.body.name === "sample.png" && lastUpload.body.bytes > 0,
    JSON.stringify(lastUpload && lastUpload.body));
  const refsAfterUpload = (await recordedFor("/api/content"))
    .filter((row) => "media" in (row.body || {})).pop()?.body.media || [];
  check("the upload added itself to the pool", refsAfterUpload.includes("sample.png"),
    JSON.stringify(refsAfterUpload));
  check("the new file has a chip", (await count('.media-chip[data-ref="sample.png"]')) === 1,
    String(await count('.media-chip[data-ref="sample.png"]')));

  await d.click({ selector: '.media-chip[data-ref="sample.png"] [data-file]' });
  await sleep(700);
  const deletes = await recordedFor("/api/media:delete");
  check("delete asks the server by name", deletes.length === 1 && deletes[0].body.name === "sample.png",
    JSON.stringify(deletes.map((row) => row.body)));
  check("the deleted file is gone from the pool",
    (await count('.media-chip[data-ref="sample.png"]')) === 0,
    String(await count('.media-chip[data-ref="sample.png"]')));

  await d.click({ selector: '.media-chip.remote [data-remove]' });
  await sleep(600);
  check("the url chip leaves the pool when removed", (await count(".media-chip.remote")) === 0,
    String(await count(".media-chip.remote")));

  // With the pool empty the preview is text only, and the note has to say why.
  // Empty it by hand: every remaining chip carries a delete button.
  for (const _ of [0, 1, 2]) {
    const left = await count(".media-chip [data-file]");
    if (!left) break;
    await d.click({ selector: ".media-chip [data-file]" });
    await sleep(500);
  }
  // The list keeps one empty "spare" node in the DOM, so count real chips.
  check("the pool is empty for the text-only preview", (await count(".media-chip[data-ref]")) === 0,
    await d.evaluate('[...document.querySelectorAll(".media-chip[data-ref]")].map((el) => el.dataset.ref).join(",")'));
  await d.click({ selector: "#btn-content-preview" });
  await sleep(400);
  const emptyNote = await textOf("#content-note");
  check("a preview with no media says it is text only", /text only/.test(emptyNote), emptyNote);
  check("the note names the empty pool", /no media in the pool/.test(emptyNote), emptyNote);

  await d.type({ selector: "#cmd" }, "content", { submit: true });
  await sleep(400);
  check("the content command lands on the content view",
    (await d.evaluate('document.getElementById("view-content").classList.contains("enter")')) === true);

  console.log("\n=== server settings ===");
  await d.type({ selector: "#cmd" }, "settings", { submit: true });
  await showView("settings");
  await d.click({ selector: "#btn-guild-read" });
  await sleep(700);
  const readStatus = await textOf("#guild-status");
  check("read names the server it read", /Mock Guild/.test(readStatus), readStatus);
  check("read fills verification", (await value("#guild-verification")) === "2",
    await value("#guild-verification"));
  check("read fills the filter", (await value("#guild-filter")) === "2", await value("#guild-filter"));
  check("read fills notifications", (await value("#guild-notifications")) === "1",
    await value("#guild-notifications"));
  check("read fills the afk timer", (await value("#guild-afk")) === "300", await value("#guild-afk"));
  check("read fills the locale", (await value("#guild-locale")) === "en-US", await value("#guild-locale"));

  await d.evaluate(`(() => {
    const el = document.getElementById("guild-verification");
    el.value = "3";
    el.dispatchEvent(new Event("change", { bubbles: true }));
  })()`);
  await d.click({ selector: "#btn-guild-save" });
  await sleep(800);
  const settingsCalls = await recordedFor("/api/settings/guild");
  check("apply sends one settings call", settingsCalls.length === 1, String(settingsCalls.length));
  check("apply names the picked server",
    settingsCalls[0]?.body?.guild === pickedGuild, String(settingsCalls[0]?.body?.guild));
  check("apply sends the level the control shows",
    settingsCalls[0]?.body?.settings?.verification_level === 3,
    JSON.stringify(settingsCalls[0]?.body?.settings));
  const settingsStatus = await textOf("#guild-status");
  check("apply reports what landed", /landed/.test(settingsStatus), settingsStatus);
  check("apply adopts the values the server answered with",
    (await value("#guild-afk")) === "900" && (await value("#guild-locale")) === "en-GB",
    `${await value("#guild-afk")} / ${await value("#guild-locale")}`);
  check("the apply button came back", (await textOf("#btn-guild-save")) === "Apply settings",
    await textOf("#btn-guild-save"));

  console.log("\n=== a finished run empties the badges ===");
  // The badge is a read of a room the run rewrote. Keep it and the card claims
  // a channel count the guild no longer has.
  const beforeBadges = await d.evaluate(
    '[...document.querySelectorAll(".server-card .server-verify")].map((el) => el.textContent).join(",")');
  check("badges are on the cards before the run ends", /ch · ok/.test(beforeBadges), beforeBadges);
  await d.evaluate('dropStaleVerify({ active: true }, { active: false }); renderGuilds();');
  await sleep(200);
  const afterBadges = await d.evaluate(
    '[...document.querySelectorAll(".server-card .server-verify")].map((el) => el.textContent).join(",")');
  check("a finished run sends every card back to unverified",
    afterBadges.split(",").every((text) => text.trim() === "unverified"), afterBadges);
  // A tick from the same run must not wipe the read the run end just took.
  await d.evaluate('dropStaleVerify({ active: true }, { active: true })');
  check("a running run leaves the badges alone",
    (await d.evaluate('Object.keys(S.verify.by_guild || {}).length')) === 0,
    String(await d.evaluate('Object.keys(S.verify.by_guild || {}).length')));

  console.log("\n=== console ===");
  const logs = await d.consoleLogs({ clear: false });
  const errors = logs.entries.filter((entry) => entry.level === "error" || entry.level === "exception");
  check("no console errors", errors.length === 0,
    errors.slice(0, 3).map((entry) => String(entry.text).slice(0, 90)).join(" | "));

  const shot = await d.screenshot({ name: "uitest-final", fullPage: true });
  console.log(`\nscreenshot: ${shot.path} (${shot.bytes} bytes)`);

  server.close();
  const failed = checks.filter((row) => !row.ok);
  console.log(`\n${checks.length - failed.length}/${checks.length} checks passed`);
  if (failed.length) {
    console.log("\nfailed:");
    for (const row of failed) console.log(`  ${row.name} — ${row.detail}`);
  }
  console.log(`\n${d.report()}`);
  return failed.length ? 1 : 0;
}

main()
  .then((code) => process.exit(code))
  .catch((error) => {
    console.error(`\nuitest crashed: ${error && error.stack ? error.stack : error}`);
    process.exit(2);
  });
