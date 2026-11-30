/* eval-cmd.cjs — one expression with the DevTools command-line API on.
 *
 *   node tools/uitest/eval-cmd.cjs [port] [@file|expression]
 *
 * probe.cjs runs without it; this one runs with it, which is what
 * getEventListeners() needs.
 */

const fs = require("fs");

const port = Number(process.argv[2] || 9333);
const arg = process.argv[3] || "document.title";
const expression = arg.startsWith("@") ? fs.readFileSync(arg.slice(1), "utf8") : arg;

async function main() {
  const list = await (await fetch(`http://localhost:${port}/json/list`)).json();
  const page = list.find((t) => t.type === "page" && !t.url.startsWith("about:"));
  if (!page) throw new Error("no page target");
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
      params: { expression, returnByValue: true, awaitPromise: true, includeCommandLineAPI: true },
    }));
  });
  ws.close();
  if (reply.error) throw new Error(JSON.stringify(reply.error));
  const { result, exceptionDetails } = reply.result;
  if (exceptionDetails) throw new Error(exceptionDetails.text + " " + (exceptionDetails.exception?.description || ""));
  console.log(typeof result.value === "string" ? result.value : JSON.stringify(result.value, null, 2));
}

main().catch((err) => { console.error("eval:", err.message); process.exit(1); });
