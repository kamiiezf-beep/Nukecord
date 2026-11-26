#!/usr/bin/env node
/**
 * Thin CLI over the brave-bridge control API.
 *
 *   node tools/brave-bridge/exec.cjs <action> '<json params>'
 *   node tools/brave-bridge/exec.cjs tabs
 *   node tools/brave-bridge/exec.cjs snapshot '{"tabId":86133207}'
 *
 * Prints the raw JSON result so the shape is never guessed at.
 */
const PORT = process.env.BRIDGE_PORT || 4517;
const BASE = `http://127.0.0.1:${PORT}`;

async function call(action, params = {}, extra = {}) {
  const response = await fetch(`${BASE}/exec`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ action, params, ...extra }),
  });
  return response.json();
}

/**
 * Params arrive either as one JSON object or as shell-safe key=value pairs.
 * PowerShell mangles quotes on native argv, so key=value is the default path;
 * values coerce to number/boolean/null when they look like one.
 */
function parseParams(args) {
  if (!args.length) return {};
  if (args.length === 1 && args[0].trim().startsWith("{")) return JSON.parse(args[0]);
  const out = {};
  for (const arg of args) {
    const eq = arg.indexOf("=");
    if (eq < 0) throw new Error(`param must be key=value, got "${arg}"`);
    const key = arg.slice(0, eq);
    const raw = arg.slice(eq + 1);
    if (raw === "true") out[key] = true;
    else if (raw === "false") out[key] = false;
    else if (raw === "null") out[key] = null;
    else if (raw !== "" && !Number.isNaN(Number(raw))) out[key] = Number(raw);
    else out[key] = raw;
  }
  return out;
}

async function main() {
  const action = process.argv[2];
  if (!action) {
    console.error("usage: exec.cjs <action> [key=value ...] [json-object]");
    process.exit(2);
  }
  let params;
  try {
    params = parseParams(process.argv.slice(3));
  } catch (error) {
    console.error(`bad params: ${error.message}`);
    process.exit(2);
  }
  const reply = await call(action, params);
  if (!reply.ok) {
    console.error(`FAILED ${action}: ${reply.error}`);
    process.exit(1);
  }
  console.log(JSON.stringify(reply.result, null, 2));
}

main().catch((error) => {
  console.error(String(error && error.message ? error.message : error));
  process.exit(1);
});
