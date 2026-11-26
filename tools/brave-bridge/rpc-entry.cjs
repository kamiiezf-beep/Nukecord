#!/usr/bin/env node
/**
 * rpc-entry — one JSON in, one JSON out, no flags to quote.
 *
 * The bench server cannot import the driver (it lives in the project, the
 * plugin lives in the config dir), so it spawns this shim and reads a single
 * line from stdout.
 *
 *   node rpc-entry.cjs '{"action":"click","params":{"text":"Sign in"}}'
 *
 * Anything unexpected still produces a single parseable line: a caller that
 * gets no JSON cannot tell a crash from a timeout.
 */
const d = require("./cdp-driver.cjs");

async function dispatch(action, params = {}) {
  switch (action) {
    case "targets":
      return d.targets();
    case "attach":
      return d.attachAction({ url: params.url, index: params.index });
    case "navigate":
      return d.navigate(params.url, { waitLoad: params.waitLoad !== false });
    case "snapshot":
      // readPage is the raw reader, so wrap it or the step log claims the call
      // never happened.
      return d.step("snapshot", { maxText: params.maxText || 8000 }, () =>
        d.readPage({ maxText: params.maxText || 8000 }),
      );
    case "text":
      return d.text();
    case "url":
      return d.url();
    case "click":
      return d.click(d.targetParams(params), { button: params.button || "left" });
    case "type":
      return d.type(d.targetParams(params), params.value ?? params.text ?? "", {
        submit: Boolean(params.submit),
        clear: params.clear !== false,
      });
    case "press":
      return d.press(params.key, { modifiers: params.modifiers || 0 });
    case "scroll":
      return d.scroll({ selector: params.selector, deltaY: params.deltaY || 600 });
    case "select":
      return d.select(d.targetParams(params), params.values || []);
    case "check":
      return d.check(d.targetParams(params), Boolean(params.checked));
    case "hover":
      return d.hover(d.targetParams(params));
    case "wait":
      return d.wait({
        selector: params.selector,
        state: params.state,
        timeoutMs: params.timeoutMs,
        ms: params.ms,
      });
    case "find":
      return d.find(params.text);
    case "screenshot":
      return d.screenshot({ fullPage: Boolean(params.fullPage), name: params.name || "shot" });
    case "console":
      return d.consoleLogs({ clear: Boolean(params.clear) });
    case "network":
      return d.network({ clear: Boolean(params.clear) });
    case "dialog":
      return d.dialog(params);
    case "upload":
      return d.upload({ selector: params.selector, files: params.files });
    case "drag":
      return d.drag({ from: params.from, to: params.to });
    case "dismissDialogs":
      return { dismissed: await d.dismissDialogs() };
    case "report":
      return d.report();
    case "steps":
      return d.steps;
    default:
      throw new Error(`unknown browser action: ${action}`);
  }
}

async function main() {
  // PowerShell strips double quotes out of argv, so the bench passes the
  // payload base64-encoded in the environment and argv stays untouched.
  const encoded = process.env.BENCH_PAYLOAD_B64;
  const raw = encoded ? Buffer.from(encoded, "base64").toString("utf8") : process.argv[2];
  if (!raw) throw new Error("usage: rpc-entry.cjs '<json>' (or set BENCH_PAYLOAD_B64)");
  const payload = JSON.parse(raw);
  const action = String(payload.action || "");
  const params = payload.params && typeof payload.params === "object" ? payload.params : {};

  try {
    const result = await dispatch(action, params);
    return { ok: true, action, result, steps: d.steps.length, log: d.report() };
  } catch (error) {
    return {
      ok: false,
      action,
      error: String(error && error.message ? error.message : error),
      steps: d.steps.length,
      log: d.report(),
    };
  }
}

main().then(
  (result) => {
    process.stdout.write(JSON.stringify(result) + "\n");
    process.exit(result.ok ? 0 : 1);
  },
  (error) => {
    process.stdout.write(
      JSON.stringify({
        ok: false,
        action: "",
        error: String(error && error.message ? error.message : error),
        steps: 0,
        log: "",
      }) + "\n",
    );
    process.exit(1);
  },
);
