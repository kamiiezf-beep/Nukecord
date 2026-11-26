#!/usr/bin/env node
/**
 * sweep — exercise every driver action against real pages and print the log.
 *
 * Two targets:
 *   http://127.0.0.1:4517/test  local page with every control shape
 *   https://httpbin.org/forms/post  a real third-party form that echoes back
 *
 * Run: node tools/brave-bridge/sweep.cjs
 */
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const d = require("./cdp-driver.cjs");

const TEST_URL = "http://127.0.0.1:4517/test";

async function main() {
  const results = [];

  // ---------------------------------------------------------- local page
  await d.attach({ url: TEST_URL }).catch(async () => {
    // no matching tab yet, fall through to navigate on whatever is open
    await d.attach({});
  });
  await d.dismissDialogs();
  await d.navigate(TEST_URL);

  const page = await d.readPage({ maxText: 400 });
  console.log(`page: ${page.title} — ${page.nodes.length} interactive nodes`);

  // text input
  await d.type({ selector: "#name" }, "Olivia Test", { submit: false });
  // textarea
  await d.type({ selector: "#notes" }, "line one\nline two", { submit: false });
  // select
  await d.select({ selector: "#size" }, ["l"]);
  // checkbox
  await d.check({ selector: "#agree" }, true);
  // radio via click on label text
  await d.click({ selector: "#plan-pro" });
  // hover
  await d.hover({ selector: "#hoverbox" });
  const hovered = await d.evaluate('document.getElementById("hoverbox").dataset.hovered');
  results.push({ action: "hover-effect", value: hovered });
  // scroll
  await d.scroll({ deltaY: 400 });
  // press
  await d.press("Tab");
  // wait for a delayed element
  await d.wait({ selector: "#late", state: "visible", timeoutMs: 6000 });
  // find by text
  const found = await d.find("Send");
  results.push({ action: "find", value: found.matches });
  // screenshot
  const shot = await d.screenshot({ name: "sweep-local" });
  results.push({ action: "screenshot", value: path.basename(shot.path) });
  // dialog: a click that opens an alert blocks the renderer until the dialog is
  // handled, so fire the click without awaiting, then answer the dialog.
  const alertClick = d.click({ selector: "#alert" }).catch((error) => error);
  await new Promise((resolve) => setTimeout(resolve, 700));
  const alertDialog = await d.dialog({ action: "get" });
  results.push({ action: "dialog-alert", value: alertDialog.message });
  await d.dialog({ action: "accept" });
  await alertClick;
  // dialog: prompt with text
  const promptClick = d.click({ selector: "#prompt" }).catch((error) => error);
  await new Promise((resolve) => setTimeout(resolve, 700));
  await d.dialog({ action: "accept", promptText: "typed into prompt" });
  await promptClick;
  const promptResult = await d.evaluate('document.getElementById("out").textContent');
  results.push({ action: "dialog-prompt", value: promptResult });
  // upload
  const tmpFile = path.join(os.tmpdir(), "bridge-upload.txt");
  fs.writeFileSync(tmpFile, "uploaded by the bench\n", "utf8");
  const up = await d.upload({ selector: "#avatar", files: [tmpFile] });
  results.push({ action: "upload", value: up.attached.join(",") });
  // drag
  await d.drag({ from: { selector: "#dragme" }, to: { selector: "#drop" } });
  const dropped = await d.evaluate('document.getElementById("drop").textContent');
  results.push({ action: "drag", value: dropped });
  // network + console
  const net = await d.network();
  results.push({ action: "network", value: `${net.count} requests` });
  const logs = await d.consoleLogs();
  results.push({ action: "console", value: `${logs.count} entries` });
  // text + url
  const bodyText = await d.text();
  results.push({ action: "text", value: `${bodyText.length} chars` });
  const href = await d.url();
  results.push({ action: "url", value: href });

  // ------------------------------------------------------- real form POST
  await d.navigate("https://httpbin.org/forms/post");
  await d.type({ selector: 'input[name="custname"]' }, "Olivia");
  await d.type({ selector: 'input[name="custtel"]' }, "555-0100");
  await d.type({ selector: 'input[name="custemail"]' }, "olivia@example.com");
  await d.check({ selector: 'input[value="bacon"]' }, true);
  await d.click({ selector: 'input[value="medium"]' });
  await d.type({ selector: 'textarea[name="comments"]' }, "sent by the bench over CDP", { submit: false });
  await d.click({ text: "Submit order" });
  await d.wait({ selector: "pre", state: "visible", timeoutMs: 20000 });
  const echoed = await d.evaluate('document.querySelector("pre").innerText');
  results.push({ action: "form-post", value: echoed.replace(/\s+/g, " ").slice(0, 160) });

  const finalShot = await d.screenshot({ name: "sweep-httpbin" });
  results.push({ action: "screenshot", value: path.basename(finalShot.path) });

  console.log("\n--- action checks ---");
  for (const row of results) console.log(`  ${row.action.padEnd(14)} ${row.value}`);

  console.log("\n--- step log ---");
  console.log(d.report());
}

main().then(
  () => process.exit(0),
  (error) => {
    console.error(`\nSWEEP FAILED: ${error && error.message ? error.message : error}`);
    console.error(d.report());
    process.exit(1);
  },
);
