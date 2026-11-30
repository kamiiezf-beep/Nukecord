/* console-watch.cjs — reload the page and print every exception it throws.
 *
 *   node tools/uitest/console-watch.cjs [port] [url]
 *
 * A top-level throw in app.js stops every binding after it, so the symptom is
 * always "the button does nothing" and never "the page is broken". This shows
 * the throw itself.
 */

const port = Number(process.argv[2] || 9333);
const url = process.argv[3] || "";

async function main() {
  const list = await (await fetch(`http://localhost:${port}/json/list`)).json();
  const page = list.find((t) => t.type === "page" && !t.url.startsWith("about:"));
  if (!page) throw new Error("no page target");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });

  let id = 0;
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const mine = ++id;
    const onMessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id !== mine) return;
      ws.removeEventListener("message", onMessage);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else resolve(msg.result);
    };
    ws.addEventListener("message", onMessage);
    ws.send(JSON.stringify({ id: mine, method, params }));
  });

  const seen = [];
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.method === "Runtime.exceptionThrown") {
      const d = msg.params.exceptionDetails;
      seen.push(`${d.text} ${d.exception?.description || ""}`.split("\n")[0]);
    }
    if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
      seen.push("console.error " + msg.params.args.map((a) => a.value ?? a.description).join(" "));
    }
  });

  await send("Runtime.enable");
  await send("Page.enable");
  if (url) await send("Page.navigate", { url });
  else await send("Page.reload", { ignoreCache: true });
  await new Promise((r) => setTimeout(r, 6000));

  ws.close();
  if (!seen.length) {
    console.log("no exceptions");
    return;
  }
  console.log(`${seen.length} error(s):`);
  for (const line of seen) console.log("  " + line);
  process.exitCode = 1;
}

main().catch((err) => { console.error("watch:", err.message); process.exit(1); });
