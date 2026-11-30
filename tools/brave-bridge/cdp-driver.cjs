#!/usr/bin/env node
/**
 * cdp-driver — drive the operator's real Brave profile over the DevTools
 * protocol, with no extension in the path.
 *
 * The `opencode` extension relays through `chrome.debugger`, but its injected
 * helpers are broken as shipped (they reference a module-scope decoder alias
 * that does not exist in the page's world) and its worker goes silent after a
 * reload. Every capability it exposes is a thin wrapper over CDP anyway, so
 * this driver talks to Brave directly:
 *
 *   brave.exe --remote-debugging-port=9333 --user-data-dir=<the real profile>
 *
 * That gives real trusted input (Input.dispatchMouseEvent / dispatchKeyEvent),
 * real screenshots, the network timeline and console stream — against the same
 * profile with the same cookies, logins and tabs.
 *
 * Every call is logged as {n, at, action, args, ok, elapsed, detail} to
 * %TEMP%\opencode\cdp-driver.jsonl and `report()` prints the step table.
 *
 *   node tools/brave-bridge/cdp-driver.cjs targets
 *   node tools/brave-bridge/cdp-driver.cjs snapshot
 *   node tools/brave-bridge/cdp-driver.cjs click text="Sign in"
 *   node tools/brave-bridge/cdp-driver.cjs type selector=#q value=hello submit=true
 *   node tools/brave-bridge/cdp-driver.cjs report
 */
const fs = require("node:fs");
const path = require("node:path");

const DEBUG_PORT = Number(process.env.BRAVE_DEBUG_PORT || 9333);
const HTTP_BASE = `http://127.0.0.1:${DEBUG_PORT}`;
const LOG_FILE = path.join(process.env.TEMP || ".", "opencode", "cdp-driver.jsonl");

// ------------------------------------------------------------------ logging
const steps = [];
let stepSeq = 0;

function record(entry) {
  stepSeq++;
  const row = { n: stepSeq, at: new Date().toISOString(), ...entry };
  steps.push(row);
  try {
    fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true });
    fs.appendFileSync(LOG_FILE, JSON.stringify(row) + "\n", "utf8");
  } catch {
    // logging never breaks the drive
  }
  return row;
}

function summarize(value) {
  if (value == null) return null;
  if (typeof value === "string") return value.length > 160 ? value.slice(0, 157) + "..." : value;
  if (Array.isArray(value)) return `${value.length} items`;
  if (typeof value === "object") {
    const keys = Object.keys(value);
    if (keys.length <= 4) return JSON.stringify(value).slice(0, 160);
    return `{${keys.slice(0, 6).join(",")},...}`;
  }
  return String(value);
}

async function step(action, args, fn) {
  const started = Date.now();
  try {
    const detail = await fn();
    record({ action, args, ok: true, elapsed: Date.now() - started, detail: summarize(detail) });
    return detail;
  } catch (error) {
    record({
      action,
      args,
      ok: false,
      elapsed: Date.now() - started,
      detail: String(error && error.message ? error.message : error),
    });
    throw error;
  }
}

// -------------------------------------------------------------------- CDP
class Session {
  constructor(wsUrl, targetInfo) {
    this.wsUrl = wsUrl;
    this.target = targetInfo;
    this.ws = null;
    this.nextId = 0;
    this.pending = new Map();
    this.events = [];
    this.console = [];
    this.network = [];
  }

  async connect() {
    // The global WebSocket arrived in Node 21. Without this guard the failure
    // reads "WebSocket is not defined" from inside a promise chain and says
    // nothing about what to do.
    if (typeof WebSocket === "undefined") {
      throw new Error(
        `CDP needs the global WebSocket (Node >= 21); this is ${process.version}. ` +
          "Upgrade Node, or run the UI suite on a machine that has it."
      );
    }
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("CDP connect timeout")), 10000);
      this.ws.addEventListener("open", () => {
        clearTimeout(timer);
        resolve();
      });
      this.ws.addEventListener("error", (event) => {
        clearTimeout(timer);
        reject(new Error(`CDP socket error: ${event.message || "unknown"}`));
      });
    });
    this.ws.addEventListener("message", (event) => this.#onMessage(event.data));
    this.ws.addEventListener("close", () => {
      for (const [, call] of this.pending) call.reject(new Error("CDP socket closed"));
      this.pending.clear();
    });
    return this;
  }

  #onMessage(raw) {
    let message;
    try {
      message = JSON.parse(typeof raw === "string" ? raw : raw.toString());
    } catch {
      return;
    }
    if (message.id != null) {
      const call = this.pending.get(message.id);
      if (!call) return;
      this.pending.delete(message.id);
      clearTimeout(call.timer);
      if (message.error) call.reject(new Error(`${message.error.message} (${message.error.code})`));
      else call.resolve(message.result);
      return;
    }
    this.events.push({ method: message.method, params: message.params, at: Date.now() });
    if (this.events.length > 500) this.events.shift();
    if (message.method === "Runtime.consoleAPICalled") {
      this.console.push({
        type: message.params.type,
        at: new Date().toISOString(),
        args: (message.params.args || []).map((a) => (a.value !== undefined ? a.value : a.description || a.type)),
      });
      if (this.console.length > 300) this.console.shift();
    }
    if (message.method === "Runtime.exceptionThrown") {
      this.console.push({
        type: "exception",
        at: new Date().toISOString(),
        args: [message.params.exceptionDetails?.exception?.description || message.params.exceptionDetails?.text],
      });
      if (this.console.length > 300) this.console.shift();
    }
    if (message.method === "Network.responseReceived") {
      this.network.push({
        url: message.params.response.url,
        status: message.params.response.status,
        type: message.params.type,
        mime: message.params.response.mimeType,
      });
      if (this.network.length > 500) this.network.shift();
    }
  }

  send(method, params = {}, timeoutMs = 30000) {
    const id = ++this.nextId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`${method} timed out after ${timeoutMs}ms`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  close() {
    try {
      this.ws.close();
    } catch {
      // already gone
    }
  }
}

// ------------------------------------------------------------------ targets
async function listTargets() {
  const response = await fetch(`${HTTP_BASE}/json/list`);
  const all = await response.json();
  return all.filter((t) => t.type === "page");
}

const state = {
  session: null,
  tabId: null,
  refs: new Map(),
};

function originOf(url) {
  try {
    const parsed = new URL(url);
    return `${parsed.protocol}//${parsed.host}`;
  } catch {
    return "";
  }
}

async function attach(match) {
  const targets = await listTargets();
  if (!targets.length) throw new Error("no page targets - is Brave running with --remote-debugging-port?");
  let target;
  if (match && match.id) target = targets.find((t) => t.id === match.id);
  else if (match && match.url) target = targets.find((t) => t.url.includes(match.url));
  else if (match && match.index != null) target = targets[match.index];
  else target = targets.find((t) => t.url.startsWith("http")) || targets[0];
  // A page can reload itself mid-attach and come back under a new id. The tab
  // is still the tab; only its handle changed, so match the url before giving
  // up on a stale id.
  if (!target && match && match.url) {
    target = targets.find((t) => t.url.includes(match.url));
  }
  if (!target) throw new Error(`no target matching ${JSON.stringify(match)}`);
  if (state.session) state.session.close();
  const session = await new Session(target.webSocketDebuggerUrl, target).connect();
  await session.send("Page.enable");
  await session.send("Runtime.enable");
  await session.send("Network.enable");
  state.session = session;
  state.tabId = target.id;
  return target;
}

async function ensureSession() {
  if (!state.session) await attach({});
  // A background or occluded tab throttles input dispatch: mouse events queue
  // for seconds and wheel events can stall outright. Keep the target in front.
  await state.session.send("Page.bringToFront", {}, 5000).catch(() => {});
  return state.session;
}

/**
 * A JS dialog blocks the renderer: every Input.* call queues behind it and the
 * page looks dead. Clear any straggler before starting real work.
 */
async function dismissDialogs() {
  if (!state.session) return false;
  try {
    await state.session.send("Page.handleJavaScriptDialog", { accept: true }, 3000);
    state.session.events.length = 0;
    return true;
  } catch {
    return false;
  }
}

// ------------------------------------------------------------- page helpers
const PRELUDE = `
  const __vis = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0;
  };
  const __path = (el) => {
    if (!el || el.nodeType !== 1) return null;
    if (el.id) {
      const sel = "#" + CSS.escape(el.id);
      if (document.querySelectorAll(sel).length === 1) return sel;
    }
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement) {
      let part = node.tagName.toLowerCase();
      if (node.id) { parts.unshift("#" + CSS.escape(node.id)); break; }
      const parent = node.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((c) => c.tagName === node.tagName);
        if (same.length > 1) part += ":nth-of-type(" + (same.indexOf(node) + 1) + ")";
      }
      parts.unshift(part);
      node = node.parentElement;
    }
    return parts.length ? parts.join(" > ") : null;
  };
  const __name = (el) => {
    const aria = el.getAttribute && el.getAttribute("aria-label");
    if (aria) return aria.trim();
    if (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") {
      return (el.getAttribute("placeholder") || el.getAttribute("name") || el.getAttribute("type") || "").trim();
    }
    return (el.innerText || el.textContent || "").trim().replace(/\\s+/g, " ").slice(0, 120);
  };
  const __role = (el) => {
    const explicit = el.getAttribute && el.getAttribute("role");
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === "a") return "link";
    if (tag === "button") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      const type = (el.getAttribute("type") || "text").toLowerCase();
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "submit" || type === "button") return "button";
      return "textbox";
    }
    return tag;
  };
  const __find = (args) => {
    if (args.selector) return document.querySelector(args.selector);
    if (args.text) {
      const want = String(args.text).trim().toLowerCase();
      const pool = Array.from(document.querySelectorAll(
        "a,button,input,textarea,select,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],label,summary"
      ));
      const exact = pool.find((el) => __name(el).toLowerCase() === want);
      if (exact) return exact;
      return pool.find((el) => __name(el).toLowerCase().includes(want)) || null;
    }
    return null;
  };
  const __center = (el) => {
    el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
    const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height };
  };
`;

function snapshotScript(maxText) {
  return `(() => {
    ${PRELUDE}
    const maxText = ${Number(maxText) || 8000};
    const nodes = [];
    const pool = document.querySelectorAll(
      "a,button,input,textarea,select,summary,label,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[contenteditable=true]"
    );
    let seq = 0;
    for (const el of pool) {
      if (nodes.length >= 400) break;
      if (!__vis(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.bottom < 0 || r.top > innerHeight + 200) continue;
      const sel = __path(el);
      if (!sel) continue;
      seq++;
      const entry = {
        ref: "r" + seq,
        role: __role(el),
        name: __name(el),
        tag: el.tagName.toLowerCase(),
        selector: sel,
        box: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
      };
      if (el.tagName === "A" && el.href) entry.href = el.href;
      if (el.tagName === "INPUT") {
        entry.inputType = el.type;
        if (el.type === "checkbox" || el.type === "radio") entry.checked = el.checked;
        if (el.value && el.type !== "password") entry.value = String(el.value).slice(0, 80);
      }
      if (el.tagName === "SELECT") {
        entry.value = el.value;
        entry.options = Array.from(el.options).slice(0, 30).map((o) => ({ value: o.value, text: (o.text || "").trim() }));
      }
      if (el.isContentEditable) entry.editable = true;
      if (el.disabled) entry.disabled = true;
      nodes.push(entry);
    }
    const text = (document.body ? document.body.innerText : "").replace(/\\n{3,}/g, "\\n\\n").slice(0, maxText);
    return {
      url: location.href,
      title: document.title,
      readyState: document.readyState,
      viewport: { w: innerWidth, h: innerHeight, scrollY: Math.round(scrollY) },
      text,
      nodes,
    };
  })()`;
}

async function evaluate(expression, timeoutMs = 30000, options = {}) {
  const session = await ensureSession();
  const result = await session.send(
    "Runtime.evaluate",
    {
      expression,
      returnByValue: true,
      awaitPromise: true,
      userGesture: true,
      // DevTools' getEventListeners() only exists when this is on. Off by
      // default: the page should be driven like a hand drives it, not like a
      // debugger inspects it.
      includeCommandLineAPI: options.commandLineAPI === true,
    },
    timeoutMs,
  );
  if (result.exceptionDetails) {
    const detail = result.exceptionDetails.exception?.description || result.exceptionDetails.text;
    throw new Error(String(detail).split("\n")[0]);
  }
  return result.result?.value;
}

// ------------------------------------------------------------------ actions
async function targets() {
  return step("targets", {}, async () => {
    const all = await listTargets();
    return all.map((t) => ({ id: t.id, title: t.title, url: t.url }));
  });
}

async function attachAction({ url, index, id } = {}) {
  return step("attach", { url, index, id }, async () => {
    const target = await attach({ url, index, id });
    return { id: target.id, title: target.title, url: target.url };
  });
}

/**
 * Open a page and attach to it. By default it reuses the tab that already
 * lives on that origin — one tab per page, navigated fresh, so a run leaves no
 * stale window behind and the next run lands in the same place. Pass
 * `reuse: false` when a throwaway tab is genuinely wanted.
 */
async function open(url, { reuse = true } = {}) {
  return step("open", { url, reuse }, async () => {
    const base = originOf(url);
    const pages = await listTargets();
    const existing = reuse && base ? pages.find((t) => originOf(t.url) === base) : null;
    let target = existing;
    if (!target) {
      const response = await fetch(`${HTTP_BASE}/json/new?${encodeURIComponent(url)}`, { method: "PUT" });
      if (!response.ok) throw new Error(`could not open a tab: HTTP ${response.status}`);
      target = await response.json();
    }
    let attached = null;
    // A fresh target can take a few hundred ms to appear in /json/list, and a
    // busy browser (a page loading, the tab bar repainting) can take longer
    // than the first handful of tries. Poll the list as well as the attach:
    // if the tab shows up under a different id, follow it.
    const deadline = Date.now() + 15000;
    let targetId = target.id;
    let lastError = null;
    while (!attached && Date.now() < deadline) {
      try {
        // Hand attach both handles: the id it was born with, and the origin to
        // fall back on when a reload gives it a new one.
        attached = await attach({ id: targetId, url: base });
        break;
      } catch (error) {
        lastError = error;
      }
      const seen = (await listTargets().catch(() => [])).find(
        (page) => page.id === target.id || originOf(page.url) === base,
      );
      if (seen && seen.id !== targetId) targetId = seen.id;
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    if (!attached) {
      const why = lastError ? `: ${lastError.message}` : "";
      throw new Error(`the new tab never showed up in /json/list${why}`);
    }
    await navigate(url);
    const title = await evaluate("document.title");
    return { id: targetId, title, url, reused: Boolean(existing) };
  });
}

async function closeTab(id) {
  return step("closeTab", { id }, async () => {
    if (!id) return { id: "", closed: false };
    let response = await fetch(`${HTTP_BASE}/json/close/${id}`);
    if (!response.ok) response = await fetch(`${HTTP_BASE}/json/close/${id}`, { method: "PUT" });
    return { id, closed: response.ok };
  });
}

/**
 * Close every tab on an origin, so the next open() starts a genuinely fresh
 * renderer. A tab left over from a crashed run can keep its CDP session and
 * silently swallow Input.* events while Runtime.evaluate still answers: the
 * page looks alive and every real click lands nowhere.
 */
async function closeOrigin(origin) {
  return step("closeOrigin", { origin }, async () => {
    if (!origin) return { origin, closed: 0 };
    const pages = await listTargets();
    const doomed = pages.filter((page) => originOf(page.url) === origin).map((page) => page.id);
    for (const id of doomed) {
      try {
        await fetch(`${HTTP_BASE}/json/close/${id}`);
      } catch {
        // the tab is gone or the browser is; nothing to close
      }
    }
    if (doomed.length) {
      state.session = null;
      state.tabId = null;
    }
    return { origin, closed: doomed.length };
  });
}

const LOCAL_ORIGIN = /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/;

async function connectionRefused(base, timeoutMs) {
  try {
    await fetch(base, { signal: AbortSignal.timeout(timeoutMs) });
    return false;
  } catch (error) {
    // A slow or hung server is still a server. Only a refusal proves the port
    // is gone; a timeout just means the answer has not arrived yet.
    const codes = [];
    let cursor = error;
    while (cursor) {
      if (cursor.code) codes.push(String(cursor.code));
      cursor = cursor.cause;
      if (cursor && Array.isArray(cursor.errors)) cursor = cursor.errors[0];
    }
    return codes.some((code) => code === "ECONNREFUSED" || code === "ECONNRESET");
  }
}

/**
 * Close localhost tabs whose port no longer answers. Rebuilds hand out a new
 * port every time, so a long session collects windows pointing at dead
 * servers — one live tab per origin is the point, and a dead origin is none.
 */
async function pruneDead({ timeoutMs = 1500 } = {}) {
  return step("pruneDead", { timeoutMs }, async () => {
    const pages = await listTargets();
    const closed = [];
    for (const page of pages) {
      const base = originOf(page.url);
      if (!LOCAL_ORIGIN.test(base)) continue;
      if (!(await connectionRefused(base, timeoutMs))) continue;
      await closeTab(page.id);
      closed.push(page.id);
    }
    return { closed: closed.length, tabs: closed };
  });
}

async function navigate(url, { waitLoad = true } = {}) {
  return step("navigate", { url, waitLoad }, async () => {
    const session = await ensureSession();
    await session.send("Page.navigate", { url });
    if (waitLoad) await waitForLoad(session, 30000);
    const title = await evaluate("document.title");
    const href = await evaluate("location.href");
    return { url: href, title };
  });
}

async function waitForLoad(session, timeoutMs) {
  const started = Date.now();
  for (;;) {
    const ready = await evaluate("document.readyState").catch(() => null);
    if (ready === "complete") return Date.now() - started;
    if (Date.now() - started > timeoutMs) throw new Error(`page load timeout after ${timeoutMs}ms`);
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
}

async function readPage({ maxText = 8000 } = {}) {
  const result = await evaluate(snapshotScript(maxText));
  state.refs.clear();
  for (const node of result.nodes || []) state.refs.set(node.ref, node);
  return result;
}

async function snapshot({ maxText = 8000 } = {}) {
  return step("snapshot", { maxText }, async () => {
    const page = await readPage({ maxText });
    return {
      url: page.url,
      title: page.title,
      nodes: page.nodes.length,
      textLength: page.text.length,
    };
  });
}

function targetParams(target) {
  if (typeof target === "string") return { selector: target };
  if (target && target.ref) {
    const known = state.refs.get(target.ref);
    if (!known) throw new Error(`unknown ref ${target.ref} — take a snapshot first`);
    return { selector: known.selector };
  }
  if (target && target.selector) return { selector: target.selector };
  if (target && target.text) return { text: target.text };
  throw new Error("target needs ref, selector or text");
}

/** Real mouse input at the element's centre, so frameworks see trusted events. */
async function click(target, { button = "left" } = {}) {
  const args = targetParams(target);
  return step("click", { ...args, button }, async () => {
    const session = await ensureSession();
    const box = await evaluate(`(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return null;
      const c = __center(el);
      return { x: c.x, y: c.y, tag: el.tagName.toLowerCase(), name: __name(el).slice(0, 80) };
    })()`);
    if (!box) throw new Error(`click target not found: ${JSON.stringify(args)}`);
    const base = { x: box.x, y: box.y, button, clickCount: 1 };
    await session.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.x, y: box.y });
    await session.send("Input.dispatchMouseEvent", { type: "mousePressed", ...base });
    await session.send("Input.dispatchMouseEvent", { type: "mouseReleased", ...base });
    return { tag: box.tag, name: box.name, x: Math.round(box.x), y: Math.round(box.y) };
  });
}

/** Real keyboard input: focus the field, then insert text and optionally Enter. */
async function type(target, text, { submit = false, clear = true } = {}) {
  const args = targetParams(target);
  return step("type", { ...args, text, submit, clear }, async () => {
    const session = await ensureSession();
    const info = await evaluate(`(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return null;
      el.scrollIntoView({ block: "center", behavior: "instant" });
      el.focus({ preventScroll: true });
      if (${clear}) {
        if (el.isContentEditable) {
          const range = document.createRange();
          range.selectNodeContents(el);
          const sel = getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
        } else if ("value" in el) {
          el.select();
        }
      }
      return { tag: el.tagName.toLowerCase(), editable: Boolean(el.isContentEditable) };
    })()`);
    if (!info) throw new Error(`type target not found: ${JSON.stringify(args)}`);

    if (clear) {
      await session.send("Input.dispatchKeyEvent", {
        type: "keyDown", key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8, nativeVirtualKeyCode: 8,
      });
      await session.send("Input.dispatchKeyEvent", {
        type: "keyUp", key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8, nativeVirtualKeyCode: 8,
      });
    }
    await session.send("Input.insertText", { text: String(text) });
    // Read the field back before submitting: Enter can blur it, and a null
    // value in the log would claim the text never landed.
    const written = await evaluate(`(() => {
      const el = document.activeElement;
      if (!el) return null;
      return el.isContentEditable ? (el.textContent || "").slice(0, 80) : String(el.value || "").slice(0, 80);
    })()`);
    if (submit) {
      for (const type of ["keyDown", "char", "keyUp"]) {
        await session.send("Input.dispatchKeyEvent", {
          type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
          text: type === "char" ? "\r" : undefined,
        });
      }
    }
    const value = await evaluate(`(() => {
      const el = document.activeElement;
      if (!el) return null;
      return el.isContentEditable ? (el.textContent || "").slice(0, 80) : String(el.value || "").slice(0, 80);
    })()`);
    return { tag: info.tag, value: written, submitted: submit };
  });
}

const KEY_MAP = {
  Enter: { key: "Enter", code: "Enter", vk: 13 },
  Escape: { key: "Escape", code: "Escape", vk: 27 },
  Tab: { key: "Tab", code: "Tab", vk: 9 },
  Backspace: { key: "Backspace", code: "Backspace", vk: 8 },
  Delete: { key: "Delete", code: "Delete", vk: 46 },
  Space: { key: " ", code: "Space", vk: 32 },
  ArrowUp: { key: "ArrowUp", code: "ArrowUp", vk: 38 },
  ArrowDown: { key: "ArrowDown", code: "ArrowDown", vk: 40 },
  ArrowLeft: { key: "ArrowLeft", code: "ArrowLeft", vk: 37 },
  ArrowRight: { key: "ArrowRight", code: "ArrowRight", vk: 39 },
  PageDown: { key: "PageDown", code: "PageDown", vk: 34 },
  PageUp: { key: "PageUp", code: "PageUp", vk: 33 },
  Home: { key: "Home", code: "Home", vk: 36 },
  End: { key: "End", code: "End", vk: 35 },
};

async function press(key, { modifiers = 0 } = {}) {
  return step("press", { key, modifiers }, async () => {
    const session = await ensureSession();
    const mapped = KEY_MAP[key] || { key, code: key, vk: 0 };
    const base = {
      key: mapped.key,
      code: mapped.code,
      windowsVirtualKeyCode: mapped.vk,
      nativeVirtualKeyCode: mapped.vk,
      modifiers,
    };
    await session.send("Input.dispatchKeyEvent", { type: "keyDown", ...base });
    if (key === "Enter") await session.send("Input.dispatchKeyEvent", { type: "char", text: "\r", ...base });
    await session.send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
    return { key, dispatched: true };
  });
}

async function scroll({ selector, deltaY = 600 } = {}) {
  return step("scroll", { selector, deltaY }, async () => {
    const session = await ensureSession();
    if (selector) {
      const box = await evaluate(`(() => {
        ${PRELUDE}
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return null;
        const c = __center(el);
        return { x: c.x, y: c.y };
      })()`);
      if (!box) throw new Error(`scroll target not found: ${selector}`);
      await session.send("Input.dispatchMouseEvent", {
        type: "mouseWheel", x: box.x, y: box.y, deltaX: 0, deltaY: -Number(deltaY),
      });
    } else {
      await session.send("Input.dispatchMouseEvent", {
        type: "mouseWheel", x: 400, y: 300, deltaX: 0, deltaY: -Number(deltaY),
      });
    }
    const after = await evaluate("({ scrollY: Math.round(scrollY), height: document.body ? document.body.scrollHeight : 0 })");
    return after;
  });
}

async function select(target, values) {
  const args = targetParams(target);
  const list = Array.isArray(values) ? values : [values];
  return step("select", { ...args, values: list }, async () => {
    const result = await evaluate(`(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return { ok: false, reason: "not found" };
      if (el.tagName !== "SELECT") return { ok: false, reason: "not a select" };
      const wanted = ${JSON.stringify(list)};
      let changed = 0;
      for (const option of el.options) {
        const hit = wanted.includes(option.value) || wanted.includes((option.text || "").trim());
        if (option.selected !== hit) { option.selected = hit; changed++; }
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { ok: true, value: el.value, changed };
    })()`);
    if (!result || !result.ok) throw new Error(`select failed: ${result ? result.reason : "no result"}`);
    return result;
  });
}

async function check(target, checked) {
  const args = targetParams(target);
  return step("check", { ...args, checked }, async () => {
    const before = await evaluate(`(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return null;
      if (el.type !== "checkbox" && el.type !== "radio") return null;
      return { checked: el.checked, selector: __path(el) };
    })()`);
    if (!before) throw new Error(`check target not found or not checkable: ${JSON.stringify(args)}`);
    if (before.checked === Boolean(checked)) return { checked: before.checked, changed: false };
    await click({ selector: before.selector });
    const after = await evaluate(`document.querySelector(${JSON.stringify(before.selector)}).checked`);
    return { checked: after, changed: true };
  });
}

async function hover(target) {
  const args = targetParams(target);
  return step("hover", { ...args }, async () => {
    const session = await ensureSession();
    const box = await evaluate(`(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return null;
      const c = __center(el);
      return { x: c.x, y: c.y, name: __name(el).slice(0, 60) };
    })()`);
    if (!box) throw new Error(`hover target not found: ${JSON.stringify(args)}`);
    await session.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.x, y: box.y });
    return { name: box.name, x: Math.round(box.x), y: Math.round(box.y) };
  });
}

async function wait({ selector, state: wanted = "visible", timeoutMs = 20000, ms } = {}) {
  return step("wait", { selector, state: wanted, timeoutMs, ms }, async () => {
    if (ms != null) {
      await new Promise((resolve) => setTimeout(resolve, Number(ms)));
      return { waited: Number(ms) };
    }
    if (!selector) throw new Error("wait needs selector or ms");
    const started = Date.now();
    const script = `(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      const want = ${JSON.stringify(wanted)};
      if (want === "detached") return el ? "waiting" : "ready";
      if (!el) return "waiting";
      if (want === "attached") return "ready";
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      const visible = r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
      if (want === "visible") return visible ? "ready" : "waiting";
      if (want === "hidden") return visible ? "waiting" : "ready";
      return "waiting";
    })()`;
    for (;;) {
      if ((await evaluate(script)) === "ready") return { selector, state: wanted, elapsed: Date.now() - started };
      if (Date.now() - started > timeoutMs) throw new Error(`timeout waiting for ${selector} ${wanted}`);
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
  });
}

async function find(text) {
  return step("find", { text }, async () => {
    const page = await readPage({ maxText: 2000 });
    const want = String(text).toLowerCase();
    const hits = page.nodes.filter((node) => (node.name || "").toLowerCase().includes(want));
    return { matches: hits.length, first: hits.slice(0, 5).map((n) => ({ ref: n.ref, role: n.role, name: n.name })) };
  });
}

async function text() {
  return step("text", {}, async () => evaluate("(document.body ? document.body.innerText : '').slice(0, 20000)"));
}

async function url() {
  return step("url", {}, async () => evaluate("location.href"));
}

async function screenshot({ fullPage = false, name = "shot" } = {}) {
  return step("screenshot", { fullPage, name }, async () => {
    const session = await ensureSession();
    let clip;
    if (fullPage) {
      const metrics = await session.send("Page.getLayoutMetrics");
      const size = metrics.cssContentSize || metrics.contentSize;
      clip = { x: 0, y: 0, width: Math.ceil(size.width), height: Math.ceil(size.height), scale: 1 };
    }
    const shot = await session.send("Page.captureScreenshot", {
      format: "png",
      captureBeyondViewport: Boolean(fullPage),
      ...(clip ? { clip } : {}),
    });
    const file = path.join(process.env.TEMP || ".", "opencode", `${name}-${Date.now()}.png`);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, Buffer.from(shot.data, "base64"));
    return { path: file, bytes: fs.statSync(file).size };
  });
}

async function consoleLogs({ clear = false } = {}) {
  return step("console", { clear }, async () => {
    const session = await ensureSession();
    const entries = session.console.slice();
    if (clear) session.console.length = 0;
    return { count: entries.length, entries: entries.slice(-40) };
  });
}

async function network({ clear = false } = {}) {
  return step("network", { clear }, async () => {
    const session = await ensureSession();
    const entries = session.network.slice();
    if (clear) session.network.length = 0;
    const byStatus = {};
    for (const entry of entries) byStatus[entry.status] = (byStatus[entry.status] || 0) + 1;
    return { count: entries.length, byStatus, entries: entries.slice(-40) };
  });
}

async function dialog({ action = "get", promptText, accept = true } = {}) {
  return step("dialog", { action, promptText, accept }, async () => {
    const session = await ensureSession();
    const opened = session.events.filter((e) => e.method === "Page.javascriptDialogOpening").slice(-1)[0];
    if (action === "get") {
      if (!opened) return { open: false };
      return {
        open: true,
        type: opened.params.type,
        message: opened.params.message,
        defaultPrompt: opened.params.defaultPrompt,
      };
    }
    if (!opened) throw new Error("no dialog is open");
    await session.send("Page.handleJavaScriptDialog", {
      accept: action === "accept" ? true : accept,
      promptText,
    });
    session.events.length = 0;
    return { handled: action, message: opened.params.message };
  });
}

/** Real file input: resolves the node over DOM, then hands Chrome the paths. */
async function upload({ selector = 'input[type="file"]', files } = {}) {
  const list = Array.isArray(files) ? files : [files];
  return step("upload", { selector, files: list }, async () => {
    if (!list.length || !list[0]) throw new Error("upload needs files=[path,...]");
    for (const file of list) {
      if (!fs.existsSync(file)) throw new Error(`file not found: ${file}`);
    }
    const session = await ensureSession();
    const doc = await session.send("DOM.getDocument", { depth: 1 });
    const found = await session.send("DOM.querySelector", { nodeId: doc.root.nodeId, selector });
    if (!found.nodeId) throw new Error(`no file input matching ${selector}`);
    await session.send("DOM.setFileInputFiles", { files: list, nodeId: found.nodeId });
    const name = await evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      return el && el.files ? Array.from(el.files).map((f) => f.name) : [];
    })()`);
    return { attached: name, count: name.length };
  });
}

/** Press on the source, glide, release on the target — HTML5 drag needs moves. */
async function drag({ from, to } = {}) {
  return step("drag", { from, to }, async () => {
    const session = await ensureSession();
    const points = await evaluate(`(() => {
      ${PRELUDE}
      const a = __find(${JSON.stringify(targetParams(from))});
      const b = __find(${JSON.stringify(targetParams(to))});
      if (!a || !b) return null;
      const p = __center(a);
      const q = __center(b);
      return { ax: p.x, ay: p.y, bx: q.x, by: q.y, label: (a.innerText || a.textContent || "").trim().slice(0, 120) };
    })()`);
    if (!points) throw new Error("drag source or target not found");

    // Mouse events alone do not start an HTML5 drag: the renderer needs the
    // drag intercepted, and the source element supplies the dragData that the
    // drop handler reads out of e.dataTransfer.
    session.events.length = 0;
    await session.send("Input.setInterceptDrags", { enabled: true }, 5000).catch(() => {});

    await session.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: points.ax, y: points.ay });
    await session.send("Input.dispatchMouseEvent", {
      type: "mousePressed", x: points.ax, y: points.ay, button: "left", clickCount: 1,
    });
    // Pass the drag threshold in small steps so dragstart fires before the
    // pointer leaves the source element.
    const steps = 14;
    for (let i = 1; i <= steps; i++) {
      const x = points.ax + ((points.bx - points.ax) * i) / steps;
      const y = points.ay + ((points.by - points.ay) * i) / steps;
      await session.send("Input.dispatchMouseEvent", {
        type: "mouseMoved", x, y, button: "left", buttons: 1,
      });
      const intercepted = session.events.find((e) => e.method === "Input.dragIntercepted");
      if (intercepted) break;
      await new Promise((resolve) => setTimeout(resolve, 20));
    }

    const intercepted = session.events.find((e) => e.method === "Input.dragIntercepted");
    let mode = "dispatch";
    let dragData = intercepted && intercepted.params.data;
    if (!dragData) {
      // Nothing interceptable on the source (a plain div with draggable is not
      // always enough); synthesise the payload so the drop handler still runs.
      mode = "synthetic";
      dragData = {
        items: [{ mimeType: "text/plain", data: String(points.label || ""), title: "", baseURL: "" }],
        files: [],
        dragOperationsMask: 1,
      };
    }

    await session.send("Input.dispatchDragEvent", {
      type: "dragEnter", x: points.bx, y: points.by, data: dragData,
    });
    await session.send("Input.dispatchDragEvent", {
      type: "dragOver", x: points.bx, y: points.by, data: dragData,
    });
    await session.send("Input.dispatchDragEvent", {
      type: "drop", x: points.bx, y: points.by, data: dragData,
    });

    await session.send("Input.dispatchMouseEvent", {
      type: "mouseReleased", x: points.bx, y: points.by, button: "left", clickCount: 1,
    });
    await session.send("Input.setInterceptDrags", { enabled: false }, 5000).catch(() => {});
    session.events.length = 0;

    const carried = dragData.items && dragData.items[0] ? dragData.items[0].data : "";
    return {
      mode,
      carried,
      from: [Math.round(points.ax), Math.round(points.ay)],
      to: [Math.round(points.bx), Math.round(points.by)],
    };
  });
}

function report() {
  const ok = steps.filter((s) => s.ok).length;
  const failed = steps.length - ok;
  const total = steps.reduce((sum, s) => sum + (s.elapsed || 0), 0);
  const lines = [`steps ${steps.length}  ok ${ok}  failed ${failed}  total ${total}ms`, ""];
  lines.push("  #  action      ms    result");
  lines.push("---  ----------  ----  ------------------------------------------");
  for (const row of steps) {
    const mark = row.ok ? " " : "!";
    const detail = row.detail == null ? "" : String(row.detail).replace(/\s+/g, " ").slice(0, 58);
    lines.push(`${String(row.n).padStart(3)}${mark} ${row.action.padEnd(10)} ${String(row.elapsed || 0).padStart(5)}  ${detail}`);
  }
  return lines.join("\n");
}

module.exports = {
  listTargets,
  attach,
  ensureSession,
  open,
  closeTab,  pruneDead,
  closeOrigin,
  originOf,
  evaluate,
  dismissDialogs,
  targets,
  attachAction,
  navigate,
  snapshot,
  readPage,
  targetParams,
  click,
  type,
  press,
  scroll,
  select,
  check,
  hover,
  wait,
  find,
  text,
  url,
  screenshot,
  consoleLogs,
  network,
  dialog,
  upload,
  drag,
  report,
  steps,
  record,
  step,
};

// ----------------------------------------------------------------------- CLI
if (require.main === module) {
  const [command, ...rest] = process.argv.slice(2);
  const args = {};
  for (const arg of rest) {
    const eq = arg.indexOf("=");
    if (eq < 0) { args._ = arg; continue; }
    const key = arg.slice(0, eq);
    const raw = arg.slice(eq + 1);
    args[key] = raw === "true" ? true : raw === "false" ? false : raw === "null" ? null
      : raw !== "" && !Number.isNaN(Number(raw)) ? Number(raw) : raw;
  }

  const commands = {
    targets: () => targets(),
    attach: () => attachAction({ url: args.url, index: args.index }),
    navigate: () => navigate(args.url || args._, { waitLoad: args.waitLoad !== false }),
    snapshot: () => readPage({ maxText: args.maxText || 8000 }),
    click: () => click(args.ref ? { ref: args.ref } : args.text ? { text: args.text } : { selector: args.selector }),
    type: () => type(
      args.ref ? { ref: args.ref } : args.selector ? { selector: args.selector } : { text: args.text },
      args.value !== undefined ? args.value : args._,
      { submit: Boolean(args.submit) },
    ),
    press: () => press(args.key || args._),
    scroll: () => scroll({ selector: args.selector, deltaY: args.deltaY || 600 }),
    select: () => select({ selector: args.selector, ref: args.ref }, String(args.values || args._).split(",")),
    check: () => check({ selector: args.selector, ref: args.ref }, Boolean(args.checked)),
    hover: () => hover({ selector: args.selector, text: args.text, ref: args.ref }),
    wait: () => wait({ selector: args.selector, state: args.state, timeoutMs: args.timeoutMs, ms: args.ms }),
    find: () => find(args._ || args.text),
    text: () => text(),
    url: () => url(),
    screenshot: () => screenshot({ fullPage: Boolean(args.fullPage), name: args.name }),
    console: () => consoleLogs({ clear: Boolean(args.clear) }),
    network: () => network({ clear: Boolean(args.clear) }),
    report: () => report(),
  };

  if (!command || !commands[command]) {
    console.error(`usage: cdp-driver.cjs <${Object.keys(commands).join("|")}> [key=value ...]`);
    process.exit(2);
  }

  commands[command]()
    .then((result) => {
      if (command === "report") console.log(result);
      else console.log(JSON.stringify(result, null, 2));
      process.exit(0);
    })
    .catch((error) => {
      console.error(`FAILED: ${error && error.message ? error.message : error}`);
      process.exit(1);
    });
}
