/*
 * audit.cjs — find controls that are painted but dead.
 *
 *   node tools/uitest/audit.cjs [port]
 *
 * A button with no click listener anywhere on its path is a control the operator
 * can press and nothing happens — the exact shape of the 2.2.2 bug, where the
 * Modules target picker had no `change` handler at all and the Refresh button
 * beside it had no handler either.
 *
 * Inputs and selects are reported separately. Most of them are read when a
 * button in the same panel is pressed, so "no listener" is not a defect there;
 * it is a hint that the value travels somewhere else.
 *
 * DevTools' getEventListeners() is the only way to see this from outside, so the
 * evaluation runs with the command-line API switched on. That is a debugger
 * affordance, not something the app has.
 */

const port = Number(process.argv[2] || 9333);

const AUDIT = String.raw`
(() => {
  const views = [...document.querySelectorAll(".view")].map((v) => v.id.replace(/^view-/, ""));
  const listenersOf = (node, type) => {
    try { return getEventListeners(node)[type] || []; } catch { return []; }
  };
  // Live if the node, or anything above it, listens for the event that would
  // fire. Document-level delegation counts, because several views work that way.
  const wired = (node, type) => {
    for (let cur = node; cur; cur = cur.parentNode) {
      if (cur.nodeType !== 1) continue;
      if (listenersOf(cur, type).length) return true;
    }
    return false;
  };
  const label = (el) => {
    const text = (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 40);
    if (el.id) return "#" + el.id;
    const data = el.dataset ? Object.keys(el.dataset) : [];
    if (data.length) return "[" + data.map((k) => "data-" + k).join(",") + "]";
    return text || el.tagName.toLowerCase();
  };
  const report = { views: {}, deadButtons: [], unwiredFields: [] };
  for (const view of views) {
    const root = document.getElementById("view-" + view);
    if (!root) continue;
    const controls = [...root.querySelectorAll("button, select, input, textarea")];
    report.views[view] = controls.length;
    for (const el of controls) {
      if (el.disabled) continue;
      const tag = el.tagName.toLowerCase();
      const type = (el.type || "").toLowerCase();
      if (tag === "button") {
        if (!wired(el, "click")) report.deadButtons.push({ view, control: label(el) });
        continue;
      }
      if (tag === "input" && (type === "button" || type === "submit")) {
        if (!wired(el, "click")) report.deadButtons.push({ view, control: label(el) });
        continue;
      }
      const events = tag === "select" ? ["change"]
        : tag === "textarea" ? ["input"]
        : type === "file" ? ["change"]
        : ["input", "change"];
      if (!events.some((event) => wired(el, event))) {
        report.unwiredFields.push({ view, control: label(el), tag });
      }
    }
  }
  return JSON.stringify(report, null, 2);
})()
`;

async function main() {
  const list = await (await fetch(`http://localhost:${port}/json/list`)).json();
  const page = list.find((t) => t.type === "page" && !t.url.startsWith("about:"));
  if (!page) throw new Error("no page target — is the panel open on that port?");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });

  const reply = await new Promise((resolve, reject) => {
    ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id === 1) resolve(msg);
    });
    ws.addEventListener("error", reject, { once: true });
    ws.send(JSON.stringify({
      id: 1,
      method: "Runtime.evaluate",
      params: { expression: AUDIT, returnByValue: true, awaitPromise: true, includeCommandLineAPI: true },
    }));
  });
  ws.close();
  if (reply.error) throw new Error(JSON.stringify(reply.error));
  const { result, exceptionDetails } = reply.result;
  if (exceptionDetails) throw new Error(exceptionDetails.text);

  const report = JSON.parse(result.value);
  console.log("controls per view:", JSON.stringify(report.views));

  if (report.deadButtons.length) {
    console.log(`${report.deadButtons.length} dead button(s):`);
    for (const row of report.deadButtons) console.log(`  ${row.view.padEnd(10)} ${row.control}`);
  } else {
    console.log("no dead buttons");
  }

  if (report.unwiredFields.length) {
    console.log(`${report.unwiredFields.length} field(s) with no listener — read on submit, usually fine:`);
    for (const row of report.unwiredFields) console.log(`  ${row.view.padEnd(10)} ${row.control}`);
  }

  if (report.deadButtons.length) process.exitCode = 1;
}

main().catch((err) => { console.error("audit:", err.message); process.exit(1); });
