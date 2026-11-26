/**
 * Bench browser driver.
 *
 * Wraps the built-in `tools.browser.*` surface so that:
 *   - every action is recorded with timing, arguments and outcome
 *   - network reads never throw (the built-in network.list fails with
 *     "Expected JSON value" once a response carries more than ~30 entries,
 *     and its default limit is 100)
 *   - element refs resolve by role/text instead of hand-copied ids
 *
 * Deliberately dependency-free and paste-ready: the whole file is valid
 * inside a code-mode execute block. Nothing here touches the filesystem,
 * Node APIs, or the network directly.
 */

function session(browser, options = {}) {
  const startedAt = Date.now();
  const steps = [];
  // The snapshot tool defaults to a shallow depth: a Wikipedia article yields
  // ~1.5 KB and 4 refs at the default, 27 KB and 64 refs at depth 20. Real
  // pages need the deep read, so that is the driver default.
  const config = { maxLimit: 29, snapshotDepth: 20, ...options };

  let tab = null;
  let lastSnapshot = null;

  const elapsed = () => Date.now() - startedAt;

  function flat(value, max = 100) {
    if (value === undefined || value === null) return "";
    const text = typeof value === "string" ? value : JSON.stringify(value);
    const one = String(text).replace(/\s+/g, " ").trim();
    return one.length > max ? `${one.slice(0, max - 1)}~` : one;
  }

  function push(action, args, ok, took, detail) {
    steps.push({
      n: steps.length + 1,
      at: elapsed(),
      action,
      args: args === undefined ? null : args,
      ok,
      elapsed: took,
      detail: detail === undefined ? null : detail,
    });
  }

  async function call(action, args, fn, summarise) {
    const at = elapsed();
    try {
      const value = await fn();
      push(action, args, true, elapsed() - at, summarise ? flat(summarise(value), 160) : null);
      return sync(value);
    } catch (error) {
      push(action, args, false, elapsed() - at, flat(error && error.message ? error.message : error, 220));
      throw error;
    }
  }

  /** Actions return the live tab state; keep our copy current so url/title never go stale. */
  function sync(value) {
    if (value && typeof value === "object" && typeof value.id === "string" && value.id.startsWith("tab_")) {
      tab = value;
    }
    return value;
  }

  function current() {
    if (!tab) throw new Error("no tab open — call open() or adopt() first");
    return tab.id;
  }

  // ---------------------------------------------------------------- tabs

  async function open(url = "about:blank", extra = {}) {
    const result = await call(
      "tabs.open",
      { url, ...extra },
      () => browser.tabs.open({ url, ...extra }),
      (r) => `${r.title} <${r.url}>`,
    );
    tab = result;
    lastSnapshot = null;
    return result;
  }

  async function adopt() {
    const list = await call("tabs.list", {}, () => browser.tabs.list({}), (r) => `${r.tabs.length} tab(s)`);
    if (!list.tabs.length) return open("about:blank");
    tab = list.tabs.find((item) => item.id === list.focusedTabID) || list.tabs[0];
    lastSnapshot = null;
    return tab;
  }

  async function focus() {
    if (!tab) throw new Error("no tab open");
    await call("tabs.focus", { tabID: tab.id }, () => browser.tabs.focus({ tabID: tab.id }));
    return tab;
  }

  async function close() {
    if (!tab) return null;
    const id = tab.id;
    const result = await call("tabs.close", { tabID: id }, () => browser.tabs.close({ tabID: id }));
    tab = null;
    lastSnapshot = null;
    return result;
  }

  async function goto(url) {
    const result = await call(
      "navigate",
      { url },
      () => browser.navigate({ tabID: current(), url }),
      (r) => `${r.title} <${r.url}>`,
    );
    tab = result;
    lastSnapshot = null;
    return result;
  }

  // ----------------------------------------------------------- snapshots

  const REF_LINE = /^\s*@(e[1-9][0-9]*)\s+\[([a-z]+)\]\s*"([^"]*)"/;

  function parseRefs(content) {
    const found = [];
    for (const line of content.split("\n")) {
      const match = REF_LINE.exec(line);
      if (!match) continue;
      found.push({ ref: `@${match[1]}`, role: match[2], name: match[3], line: line.trim() });
    }
    return found;
  }

  async function snapshot(extra = {}) {
    const args = { depth: config.snapshotDepth, ...extra };
    const result = await call(
      "snapshot",
      args,
      () => browser.snapshot({ tabID: current(), ...args }),
      (r) => `${r.content.length}B${r.truncated ? " truncated" : ""} ${parseRefs(r.content).length} refs`,
    );
    lastSnapshot = { content: result.content, truncated: result.truncated, refs: parseRefs(result.content) };
    return result;
  }

  /**
   * The built-in find walks the same shallow snapshot, so on a large page it
   * answers `truncated` with zero matches even when the text is on screen.
   * Search a deep snapshot locally instead; findTool() stays as the raw probe.
   */
  async function find(text, extra = {}) {
    const snap = await snapshot(extra);
    const needle = text.toLowerCase();
    const lines = snap.content.split("\n").filter((line) => line.toLowerCase().includes(needle));
    push("find(local)", { text }, true, 0, `${lines.length} line(s)`);
    return { content: lines.join("\n"), hits: lines.length, truncated: snap.truncated, source: "deep-snapshot" };
  }

  async function findTool(text, extra = {}) {
    return call(
      "find",
      { text, ...extra },
      () => browser.find({ tabID: current(), text, ...extra }),
      (r) => `${r.content.length}B${r.truncated ? " truncated" : ""}`,
    );
  }

  function all(match) {
    if (!lastSnapshot) throw new Error("no snapshot yet — call snapshot() or find() first");
    if (typeof match === "string" && /^@?e[1-9][0-9]*$/.test(match)) {
      const ref = match.startsWith("@") ? match : `@${match}`;
      return lastSnapshot.refs.filter((item) => item.ref === ref);
    }
    const spec = typeof match === "string" ? { name: match } : match;
    const role = spec.role ? spec.role.toLowerCase() : null;
    const needle = (spec.name || "").toLowerCase();
    return lastSnapshot.refs.filter(
      (item) => (!role || item.role === role) && (!needle || item.name.toLowerCase().includes(needle)),
    );
  }

  function resolve(match, index = 0) {
    const matches = all(match);
    if (!matches.length) {
      const seen = lastSnapshot ? lastSnapshot.refs.slice(0, 12).map((r) => `${r.ref}[${r.role}]${r.name}`) : [];
      throw new Error(`no element matched ${flat(match, 60)}; first refs: ${seen.join(", ")}`);
    }
    return matches[index];
  }

  // ------------------------------------------------------------- actions

  async function click(target, extra = {}) {
    const hit = resolve(target);
    return call(
      "click",
      { ref: hit.ref, name: hit.name, ...extra },
      () => browser.click({ tabID: current(), ref: hit.ref, ...extra }),
      (r) => `${hit.role} ${hit.name} <${r.url}>`,
    );
  }

  async function fill(target, text) {
    const hit = resolve(target);
    return call(
      "fill",
      { ref: hit.ref, name: hit.name, text },
      () => browser.fill({ tabID: current(), ref: hit.ref, text }),
      () => `${hit.name} <- ${flat(text, 40)}`,
    );
  }

  async function fillForm(fields) {
    const resolved = fields.map((field) => {
      const hit = resolve(field.target);
      if (field.type === "select") return { ref: hit.ref, type: "select", values: field.values };
      if (field.type === "check") return { ref: hit.ref, type: "check", checked: field.checked };
      return { ref: hit.ref, type: "text", value: field.value };
    });
    return call(
      "fill_form",
      resolved.map((f) => `${f.ref}:${f.type}`),
      () => browser.fill_form({ tabID: current(), fields: resolved }),
      () => `${resolved.length} fields`,
    );
  }

  async function select(target, values) {
    const hit = resolve(target);
    return call(
      "select",
      { ref: hit.ref, values },
      () => browser.select({ tabID: current(), ref: hit.ref, values }),
      () => `${hit.name} <- ${values.join(",")}`,
    );
  }

  async function check(target, checked = true) {
    const hit = resolve(target);
    return call(
      "check",
      { ref: hit.ref, name: hit.name, checked },
      () => browser.check({ tabID: current(), ref: hit.ref, checked }),
      () => `${hit.name}=${checked}`,
    );
  }

  async function press(key) {
    return call("press", { key }, () => browser.press({ tabID: current(), key }));
  }

  async function hover(target) {
    const hit = resolve(target);
    return call(
      "hover",
      { ref: hit.ref, name: hit.name },
      () => browser.hover({ tabID: current(), ref: hit.ref }),
      () => hit.name,
    );
  }

  async function scroll(deltaY, deltaX = 0) {
    return call("scroll", { deltaY, deltaX }, () => browser.scroll({ tabID: current(), deltaY, deltaX }));
  }

  async function wait(condition = "load", extra = {}) {
    return call(
      "wait",
      { condition, ...extra },
      () => browser.wait({ tabID: current(), condition, ...extra }),
      (r) => `${condition} -> ${flat(r.title || r.url || "settled", 60)}`,
    );
  }

  async function back() {
    const result = await call("back", {}, () => browser.back({ tabID: current() }), (r) => r.url);
    tab = result;
    lastSnapshot = null;
    return result;
  }

  async function forward() {
    const result = await call("forward", {}, () => browser.forward({ tabID: current() }), (r) => r.url);
    tab = result;
    lastSnapshot = null;
    return result;
  }

  async function reload() {
    const result = await call("reload", {}, () => browser.reload({ tabID: current() }), (r) => r.url);
    tab = result;
    lastSnapshot = null;
    return result;
  }

  async function frames() {
    return call("frames", {}, () => browser.frames({ tabID: current() }), (r) => `${r.frames.length} frame(s)`);
  }

  async function evaluate(script, extra = {}) {
    const result = await call(
      "evaluate",
      { script: flat(script, 60), ...extra },
      () => browser.evaluate({ tabID: current(), script, ...extra }),
      (r) => flat(r.value, 120),
    );
    return result.value;
  }

  async function consoleMessages(extra = {}) {
    return call(
      "console",
      extra,
      () => browser.console({ tabID: current(), ...extra }),
      (r) => `${r.messages.length} msg${r.truncated ? " truncated" : ""}`,
    );
  }

  async function shot(extra = {}) {
    return call(
      "screenshot",
      extra,
      () => browser.screenshot({ tabID: current(), ...extra }),
      (r) => (r.path ? flat(r.path, 80) : "image returned"),
    );
  }

  async function dialog(action = "get", promptText) {
    return call(
      "dialog",
      { action, promptText },
      () => browser.dialog({ tabID: current(), action, promptText }),
      (r) => (r.dialog ? `${r.dialog.type}: ${flat(r.dialog.message, 60)}` : "no dialog"),
    );
  }

  async function files() {
    return call("files.list", {}, () => browser.files.list({ tabID: current() }), (r) => `${r.files.length} file(s)`);
  }

  // ------------------------------------------------------------- network

  /**
   * The built-in list call is capped in practice at roughly 29 entries; the
   * tool advertises 500 with a default of 100, so an unqualified call always
   * fails on a busy page. Clamp, then degrade until something answers.
   */
  async function net(extra = {}) {
    const requested = Number.isFinite(extra.limit) ? extra.limit : config.maxLimit;
    const caps = [];
    for (let cap = Math.min(requested, config.maxLimit); cap >= 1; cap = Math.floor(cap / 2)) {
      caps.push(cap);
      if (cap === 1) break;
    }
    if (!caps.includes(1)) caps.push(1);

    const at = elapsed();
    let lastError = null;
    for (const limit of caps) {
      try {
        const result = await browser.network.list({ tabID: current(), ...extra, limit });
        push("network.list", { ...extra, limit }, true, elapsed() - at, `${result.requests.length} reqs${result.truncated ? " truncated" : ""}`);
        return {
          requests: result.requests,
          truncated: result.truncated,
          dropped: result.dropped,
          limit,
          degraded: result.truncated === true || limit < requested,
          error: null,
        };
      } catch (error) {
        lastError = error;
      }
    }
    push("network.list", extra, false, elapsed() - at, `every limit failed: ${flat(lastError, 140)}`);
    return {
      requests: [],
      truncated: true,
      dropped: 0,
      limit: 0,
      degraded: true,
      error: flat(lastError && lastError.message ? lastError.message : lastError, 200),
    };
  }

  const RESOURCE_TYPES = [
    "document",
    "stylesheet",
    "image",
    "media",
    "font",
    "script",
    "xhr",
    "fetch",
    "eventsource",
    "websocket",
    "manifest",
    "other",
  ];

  /** Per-type sweep: recovers coverage far past the single-call ceiling. */
  async function netAll() {
    const byId = new Map();
    const perType = {};
    for (const resourceType of RESOURCE_TYPES) {
      const page = await net({ resourceType });
      perType[resourceType] = page.requests.length;
      for (const request of page.requests) byId.set(request.id, request);
    }
    const requests = [...byId.values()].sort((a, b) => a.timestampMs - b.timestampMs);
    return { requests, perType, total: requests.length };
  }

  async function netGet(id, extra = {}) {
    return call(
      "network.get",
      { id, ...extra },
      () => browser.network.get({ tabID: current(), id, ...extra }),
      (r) => `${r.request.method} ${flat(r.request.url, 60)} ${r.request.statusCode ?? ""}`,
    );
  }

  // -------------------------------------------------------------- output

  function note(text) {
    push("note", null, true, 0, flat(text, 160));
  }

  function report() {
    const text = steps
      .map((step) => {
        const stamp = `${String(step.at).padStart(6)}ms`;
        const mark = step.ok ? "ok  " : "FAIL";
        const args = flat(step.args, 74).padEnd(74);
        return `${stamp} ${mark} ${step.action.padEnd(14)} ${args} ${String(step.elapsed).padStart(5)}ms ${step.detail || ""}`.trimEnd();
      })
      .join("\n");
    return {
      startedAt: new Date(startedAt).toISOString(),
      elapsedMs: elapsed(),
      steps,
      ok: steps.filter((step) => step.ok).length,
      failed: steps.filter((step) => !step.ok).length,
      text,
    };
  }

  // No accessors: the code-mode sandbox rejects getter properties in object
  // literals ("Only init object properties are supported"), so live state is
  // read through state() instead.
  return {
    steps,
    state: () => ({
      tab,
      refs: lastSnapshot ? lastSnapshot.refs : [],
      truncated: lastSnapshot ? lastSnapshot.truncated : null,
    }),
    open,
    adopt,
    focus,
    close,
    goto,
    snapshot,
    find,
    findTool,
    all,
    resolve,
    click,
    fill,
    fillForm,
    select,
    check,
    press,
    hover,
    scroll,
    wait,
    back,
    forward,
    reload,
    frames,
    evaluate,
    console: consoleMessages,
    shot,
    dialog,
    files,
    net,
    netAll,
    netGet,
    note,
    report,
  };
}
