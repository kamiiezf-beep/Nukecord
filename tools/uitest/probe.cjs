/*
 * probe.cjs — read the running app over CDP, print a short report.
 *
 *   node tools/uitest/probe.cjs [port] [expression]
 *
 * Exists so a packaged build can be inspected without opening devtools: the
 * same channel the UI suite uses, pointed at whatever is listening.
 */

const fs = require("fs");

const port = Number(process.argv[2] || 9444);
/* A bare expression is convenient from bash; `@file.js` keeps PowerShell from
 * eating the quotes in a selector. */
const arg = process.argv[3] || "document.title";
const expression = arg.startsWith("@") ? fs.readFileSync(arg.slice(1), "utf8") : arg;

async function main() {
  const list = await (await fetch(`http://localhost:${port}/json/list`)).json();
  const page = list.find((t) => t.type === "page");
  if (!page) throw new Error("no page target");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  const reply = await new Promise((resolve, reject) => {
    const id = 1;
    ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id === id) resolve(msg);
    });
    ws.addEventListener("error", reject, { once: true });
    ws.send(JSON.stringify({
      id,
      method: "Runtime.evaluate",
      params: { expression, returnByValue: true, awaitPromise: true },
    }));
  });
  ws.close();
  if (reply.error) throw new Error(JSON.stringify(reply.error));
  const { result, exceptionDetails } = reply.result;
  if (exceptionDetails) throw new Error(exceptionDetails.text + " " + (exceptionDetails.exception?.description || ""));
  console.log(typeof result.value === "string" ? result.value : JSON.stringify(result.value, null, 2));
}

main().catch((err) => { console.error("probe:", err.message); process.exit(1); });
