#!/usr/bin/env node
/**
 * run — drive the real Nukecord UI in the operator's real Brave and assert what
 * it did. The mock is the backend; this file is the user's hands.
 *
 *   node tools/uitest/run.cjs
 *
 * Needs Brave on --remote-debugging-port=9333 (tools/brave-bridge/ensure-cdp.cjs
 * guarantees that). A fresh tab is opened for the test and left on screen, so
 * whatever the operator had open is untouched.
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
  const { server, url, port } = await mock.start(0);
  mockUrl = url.replace(/\/+$/, "");
  console.log(`mock: ${mockUrl}`);

  // A dedicated tab, so the test never navigates over the operator's work.
  await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/new?${encodeURIComponent(url)}`, { method: "PUT" });
  await sleep(500);
  await d.attach({ url: `127.0.0.1:${port}` });
  await d.consoleLogs({ clear: true });
  await d.navigate(url);
  await d.wait({ selector: ".server-card", state: "visible", timeoutMs: 20000 });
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
  check("a toast confirms the read-back", (await count(".toast")) >= 1, String(await count(".toast")));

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
  const sweepToasts = await d.evaluate('[...document.querySelectorAll(".toast")].map((t) => t.textContent)');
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
  check("a toast confirms the save", (await count(".toast")) >= 1, String(await count(".toast")));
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
  await d.press("2");
  await sleep(250);
  check("2 goes to fleet",
    (await d.evaluate('document.getElementById("view-fleet").classList.contains("enter")')) === true);
  await d.press("4");
  await sleep(250);
  check("4 goes to the log",
    (await d.evaluate('document.getElementById("view-log").classList.contains("enter")')) === true);
  await d.press("/");
  await sleep(150);
  check("slash puts the caret in the command box",
    (await d.evaluate("document.activeElement.id")) === "cmd");
  await d.press("3");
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
