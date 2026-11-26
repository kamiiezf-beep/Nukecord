#!/usr/bin/env node
/**
 * brave-driver — full browser action set over the opencode extension bridge.
 *
 * The extension exposes 33 actions, but every action that serialises a helper
 * into the page (snapshot, click, type, press, hover, select, check, drag,
 * wait, upload) ships broken: the injected body starts with a reference to a
 * module-scope decoder alias that does not exist in the page's world, so it
 * throws `ReferenceError: _0x12115c is not defined`. Patching the bundle on
 * disk does not help while the service worker stays resident.
 *
 * `eval` is unaffected — it goes straight to `Runtime.evaluate` in the page's
 * main world with `returnByValue`, `awaitPromise` and `userGesture`. That is
 * the same primitive the broken helpers use, so this driver reimplements the
 * whole interaction surface on top of it:
 *
 *   native actions  navigate, tabs, eval, screenshot, logs, target, release
 *   rebuilt here    snapshot, click, type, press, scroll, select, check,
 *                   hover, wait, find, network, text, url
 *
 * Every call is logged as {n, at, action, args, ok, elapsed, detail} so a
 * session can be replayed step by step.
 *
 *   node tools/brave-bridge/driver.cjs snapshot
 *   node tools/brave-bridge/driver.cjs click text="Sign in"
 *   node tools/brave-bridge/driver.cjs type selector=#q text=hello submit=true
 *   node tools/brave-bridge/driver.cjs report
 */
const fs = require("node:fs");
const path = require("node:path");

const PORT = Number(process.env.BRIDGE_PORT || 4517);
const BASE = `http://127.0.0.1:${PORT}`;
const LOG_FILE = path.join(process.env.TEMP || ".", "opencode", "bridge-driver.jsonl");

// ---------------------------------------------------------------- transport
async function exec(action, params = {}, options = {}) {
  const started = Date.now();
  const response = await fetch(`${BASE}/exec`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ action, params, timeoutMs: options.timeoutMs }),
  });
  const reply = await response.json();
  return { ...reply, elapsed: reply.elapsed != null ? reply.elapsed : Date.now() - started };
}

// ------------------------------------------------------------------- state
const state = {
  tabId: null,
  refs: new Map(), // ref -> { selector, role, name }
  refSeq: 0,
  steps: [],
  stepSeq: 0,
};

function record(entry) {
  state.stepSeq++;
  const row = { n: state.stepSeq, at: new Date().toISOString(), ...entry };
  state.steps.push(row);
  try {
    fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true });
    fs.appendFileSync(LOG_FILE, JSON.stringify(row) + "\n", "utf8");
  } catch {
    // logging must never break the drive
  }
  return row;
}

/** Run one step, log it, and rethrow with context. */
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

// -------------------------------------------------------------- page scripts
// Everything below runs inside the page. No template interpolation is used in
// the page source itself so braces and dollars survive the round trip.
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
      if (node.id) {
        parts.unshift("#" + CSS.escape(node.id));
        break;
      }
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
    const labelled = el.getAttribute && el.getAttribute("aria-labelledby");
    if (labelled) {
      const t = labelled.split(/\\s+/).map((id) => document.getElementById(id)).filter(Boolean)
        .map((n) => (n.innerText || "").trim()).join(" ").trim();
      if (t) return t;
    }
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
    if (args.ref && globalThis.__braveRefs && globalThis.__braveRefs[args.ref]) {
      return document.querySelector(globalThis.__braveRefs[args.ref]);
    }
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
`;

function snapshotScript(maxText, includeAll) {
  return `(() => {
    ${PRELUDE}
    const maxText = ${Number(maxText) || 8000};
    const refs = {};
    const nodes = [];
    const pool = document.querySelectorAll(${JSON.stringify(
      includeAll
        ? "body *"
        : "a,button,input,textarea,select,summary,label,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[contenteditable=true]",
    )});
    let seq = 0;
    for (const el of pool) {
      if (nodes.length >= 400) break;
      if (!__vis(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.bottom < 0 || r.top > innerHeight + 200) continue;
      const sel = __path(el);
      if (!sel) continue;
      seq++;
      const ref = "r" + seq;
      refs[ref] = sel;
      const entry = {
        ref,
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
        if (el.value && el.type !== "password") entry.value = el.value.slice(0, 80);
      }
      if (el.tagName === "SELECT") {
        entry.value = el.value;
        entry.options = Array.from(el.options).slice(0, 30).map((o) => ({ value: o.value, text: (o.text || "").trim() }));
      }
      if (el.isContentEditable) entry.editable = true;
      if (el.disabled) entry.disabled = true;
      nodes.push(entry);
    }
    globalThis.__braveRefs = refs;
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

// ------------------------------------------------------------------- actions
async function evaluate(expression, options = {}) {
  const reply = await exec("eval", { expression }, options);
  if (!reply.ok) throw new Error(reply.error);
  return reply.result;
}

async function ensureTab() {
  if (state.tabId != null) return state.tabId;
  const reply = await exec("tabs", {});
  if (!reply.ok) throw new Error(reply.error);
  const active = (reply.result || []).find((tab) => tab.active);
  if (!active) throw new Error("no active tab");
  state.tabId = active.id;
  return state.tabId;
}

async function navigate(url, { newTab = false } = {}) {
  return step("navigate", { url, newTab }, async () => {
    const reply = await exec("navigate", { url, newTab });
    if (!reply.ok) throw new Error(reply.error);
    state.tabId = reply.result.tabId;
    state.refs.clear();
    return reply.result;
  });
}

async function tabs(params = {}) {
  return step("tabs", params, async () => {
    const reply = await exec("tabs", params);
    if (!reply.ok) throw new Error(reply.error);
    if (params.switchTo != null) state.tabId = Number(params.switchTo);
    return reply.result;
  });
}

async function snapshot({ maxText = 8000, includeAll = false } = {}) {
  return step("snapshot", { maxText, includeAll }, async () => {
    await ensureTab();
    const result = await evaluate(snapshotScript(maxText, includeAll));
    state.refs.clear();
    for (const node of result.nodes || []) state.refs.set(node.ref, node);
    return {
      url: result.url,
      title: result.title,
      nodes: result.nodes ? result.nodes.length : 0,
      textLength: (result.text || "").length,
    };
  });
}

/** Full snapshot payload, not the compact log summary. */
async function readPage({ maxText = 8000 } = {}) {
  await ensureTab();
  const result = await evaluate(snapshotScript(maxText, false));
  state.refs.clear();
  for (const node of result.nodes || []) state.refs.set(node.ref, node);
  return result;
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

async function click(target, { clickCount = 1 } = {}) {
  const args = targetParams(target);
  return step("click", { ...args, clickCount }, async () => {
    const script = `(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return { ok: false, reason: "not found" };
      el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" });
      const r = el.getBoundingClientRect();
      const opts = { bubbles: true, cancelable: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2, button: 0, view: window };
      for (const type of ["pointerover", "pointerenter", "mouseover", "mousemove", "pointerdown", "mousedown", "pointerup", "mouseup"]) {
        el.dispatchEvent(new MouseEvent(type, opts));
      }
      el.focus && el.focus({ preventScroll: true });
      el.click();
      return { ok: true, tag: el.tagName.toLowerCase(), text: __name(el).slice(0, 80), url: location.href };
    })()`;
    const result = await evaluate(script);
    if (!result || !result.ok) throw new Error(`click target not found: ${JSON.stringify(args)}`);
    return result;
  });
}

async function type(target, text, { submit = false, clear = true } = {}) {
  const args = targetParams(target);
  return step("type", { ...args, text, submit, clear }, async () => {
    const script = `(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return { ok: false, reason: "not found" };
      el.scrollIntoView({ block: "center", behavior: "instant" });
      el.focus({ preventScroll: true });
      const value = ${JSON.stringify(String(text))};
      const editable = el.isContentEditable;
      if (editable) {
        el.textContent = ${clear} ? value : (el.textContent || "") + value;
        el.dispatchEvent(new InputEvent("input", { bubbles: true, data: value, inputType: "insertText" }));
      } else {
        const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value");
        const next = ${clear} ? value : ((el.value || "") + value);
        if (setter && setter.set) setter.set.call(el, next); else el.value = next;
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
      }
      let submitted = false;
      if (${submit}) {
        const form = el.closest("form");
        if (form && form.requestSubmit) { form.requestSubmit(); submitted = true; }
        else if (form) { form.submit(); submitted = true; }
        else {
          el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
          el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
        }
      }
      return { ok: true, tag: el.tagName.toLowerCase(), value: editable ? (el.textContent || "").slice(0, 80) : String(el.value).slice(0, 80), submitted };
    })()`;
    const result = await evaluate(script);
    if (!result || !result.ok) throw new Error(`type target not found: ${JSON.stringify(args)}`);
    return result;
  });
}

const KEY_CODES = {
  Enter: 13, Escape: 27, Tab: 9, Backspace: 8, Delete: 46, Space: 32,
  ArrowUp: 38, ArrowDown: 40, ArrowLeft: 37, ArrowRight: 39,
  Home: 36, End: 35, PageUp: 33, PageDown: 34,
};

async function press(key) {
  return step("press", { key }, async () => {
    const script = `(() => {
      const code = ${KEY_CODES[key] || 0};
      const el = document.activeElement || document.body;
      const init = { key: ${JSON.stringify(key)}, code: ${JSON.stringify(key)}, keyCode: code, which: code, bubbles: true, cancelable: true };
      const down = new KeyboardEvent("keydown", init);
      el.dispatchEvent(down);
      el.dispatchEvent(new KeyboardEvent("keypress", init));
      el.dispatchEvent(new KeyboardEvent("keyup", init));
      if (${JSON.stringify(key)} === "Enter" && el.form && el.form.requestSubmit) el.form.requestSubmit();
      return { ok: true, on: el.tagName ? el.tagName.toLowerCase() : "document", defaultPrevented: down.defaultPrevented };
    })()`;
    return evaluate(script);
  });
}

async function scroll({ selector, deltaY = 600 } = {}) {
  return step("scroll", { selector, deltaY }, async () => {
    const script = `(() => {
      ${PRELUDE}
      const delta = ${Number(deltaY)};
      const sel = ${JSON.stringify(selector || null)};
      if (sel) {
        const el = document.querySelector(sel);
        if (!el) return { ok: false, reason: "not found" };
        el.scrollBy({ top: delta, behavior: "instant" });
        return { ok: true, target: "element", scrollTop: Math.round(el.scrollTop) };
      }
      window.scrollBy({ top: delta, behavior: "instant" });
      return { ok: true, target: "window", scrollY: Math.round(window.scrollY) };
    })()`;
    const result = await evaluate(script);
    if (!result || !result.ok) throw new Error(`scroll target not found: ${selector}`);
    return result;
  });
}

async function select(target, values) {
  const args = targetParams(target);
  const list = Array.isArray(values) ? values : [values];
  return step("select", { ...args, values: list }, async () => {
    const script = `(() => {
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
    })()`;
    const result = await evaluate(script);
    if (!result || !result.ok) throw new Error(`select failed: ${result ? result.reason : "no result"}`);
    return result;
  });
}

async function check(target, checked) {
  const args = targetParams(target);
  return step("check", { ...args, checked }, async () => {
    const script = `(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return { ok: false, reason: "not found" };
      if (el.type !== "checkbox" && el.type !== "radio") return { ok: false, reason: "not checkable" };
      const want = ${Boolean(checked)};
      if (el.checked !== want) el.click();
      return { ok: true, checked: el.checked };
    })()`;
    const result = await evaluate(script);
    if (!result || !result.ok) throw new Error(`check failed: ${result ? result.reason : "no result"}`);
    return result;
  });
}

async function hover(target) {
  const args = targetParams(target);
  return step("hover", { ...args }, async () => {
    const script = `(() => {
      ${PRELUDE}
      const el = __find(${JSON.stringify(args)});
      if (!el) return { ok: false, reason: "not found" };
      el.scrollIntoView({ block: "center", behavior: "instant" });
      const r = el.getBoundingClientRect();
      const opts = { bubbles: true, cancelable: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2, view: window };
      for (const type of ["pointerover", "pointerenter", "mouseover", "mousemove"]) el.dispatchEvent(new MouseEvent(type, opts));
      return { ok: true, tag: el.tagName.toLowerCase(), text: __name(el).slice(0, 60) };
    })()`;
    const result = await evaluate(script);
    if (!result || !result.ok) throw new Error(`hover target not found: ${JSON.stringify(args)}`);
    return result;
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
      if (!el) return ${JSON.stringify(wanted)} === "detached" ? "ready" : "waiting";
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      const visible = r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
      const want = ${JSON.stringify(wanted)};
      if (want === "attached") return "ready";
      if (want === "detached") return "waiting";
      if (want === "visible") return visible ? "ready" : "waiting";
      if (want === "hidden") return visible ? "waiting" : "ready";
      return "waiting";
    })()`;
    for (;;) {
      if ((await evaluate(script)) === "ready") return { selector, state: wanted, elapsed: Date.now() - started };
      if (Date.now() - started > timeoutMs) throw new Error(`timeout waiting for ${selector} ${wanted} after ${timeoutMs}ms`);
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
  });
}

async function find(text) {
  return step("find", { text }, async () => {
    const page = await readPage({ maxText: 2000 });
    const want = String(text).toLowerCase();
    const hits = (page.nodes || []).filter((node) => (node.name || "").toLowerCase().includes(want));
    return { matches: hits.length, first: hits.slice(0, 5).map((n) => ({ ref: n.ref, role: n.role, name: n.name })) };
  });
}

async function text() {
  return step("text", {}, async () => {
    await ensureTab();
    const value = await evaluate("(document.body ? document.body.innerText : '').slice(0, 20000)");
    return value;
  });
}

async function url() {
  return step("url", {}, async () => {
    await ensureTab();
    return evaluate("location.href");
  });
}

async function logs() {
  return step("logs", {}, async () => {
    const reply = await exec("logs", {});
    if (!reply.ok) throw new Error(reply.error);
    return reply.result;
  });
}

async function screenshot({ fullPage = false } = {}) {
  return step("screenshot", { fullPage }, async () => {
    const reply = await exec("screenshot", { fullPage });
    if (!reply.ok) throw new Error(reply.error);
    return reply.result;
  });
}

/**
 * Resource timeline. The extension has no network action, so this reads the
 * page's own performance entries — initiator type, duration, transfer size.
 */
async function network() {
  return step("network", {}, async () => {
    await ensureTab();
    const script = `(() => {
      const entries = performance.getEntriesByType("resource").map((e) => ({
        name: e.name.length > 200 ? e.name.slice(0, 200) : e.name,
        type: e.initiatorType,
        ms: Math.round(e.duration),
        bytes: e.transferSize || 0,
        status: e.responseStatus || 0,
      }));
      const byType = {};
      for (const e of entries) byType[e.type] = (byType[e.type] || 0) + 1;
      return { total: entries.length, byType, entries: entries.slice(-60) };
    })()`;
    return evaluate(script);
  });
}

async function target() {
  return step("target", {}, async () => {
    const reply = await exec("target", {});
    if (!reply.ok) throw new Error(reply.error);
    return reply.result;
  });
}

async function release() {
  return step("release", {}, async () => {
    const reply = await exec("release", {});
    if (!reply.ok) throw new Error(reply.error);
    state.tabId = null;
    state.refs.clear();
    return reply.result;
  });
}

// -------------------------------------------------------------------- report
function report() {
  const rows = state.steps;
  const ok = rows.filter((r) => r.ok).length;
  const failed = rows.length - ok;
  const total = rows.reduce((sum, r) => sum + (r.elapsed || 0), 0);
  const lines = [];
  lines.push(`steps ${rows.length}  ok ${ok}  failed ${failed}  total ${total}ms`);
  lines.push("");
  lines.push("  #  action      ms    result");
  lines.push("---  ----------  ----  ------------------------------------------");
  for (const row of rows) {
    const mark = row.ok ? " " : "!";
    const detail = row.detail == null ? "" : String(row.detail).replace(/\s+/g, " ").slice(0, 60);
    lines.push(
      `${String(row.n).padStart(3)}${mark} ${row.action.padEnd(10)} ${String(row.elapsed || 0).padStart(5)}  ${detail}`,
    );
  }
  return lines.join("\n");
}

module.exports = {
  exec,
  state,
  step,
  record,
  navigate,
  tabs,
  snapshot,
  readPage,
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
  logs,
  screenshot,
  network,
  target,
  release,
  evaluate,
  report,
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
    snapshot: () => readPage({ maxText: args.maxText || 8000 }),
    click: () => click(args.text ? { text: args.text } : args.ref ? { ref: args.ref } : { selector: args.selector }),
    type: () => type(
      args.text !== undefined && args.selector === undefined && args.ref === undefined
        ? { selector: args._ }
        : args.ref ? { ref: args.ref } : { selector: args.selector },
      args.value !== undefined ? args.value : args._,
      { submit: Boolean(args.submit) },
    ),
    press: () => press(args.key || args._),
    scroll: () => scroll({ selector: args.selector, deltaY: args.deltaY || 600 }),
    select: () => select(args.selector || args.ref ? { selector: args.selector, ref: args.ref } : { text: args.text }, String(args.values || args._).split(",")),
    check: () => check({ selector: args.selector, ref: args.ref }, Boolean(args.checked)),
    hover: () => hover({ selector: args.selector, text: args.text, ref: args.ref }),
    wait: () => wait({ selector: args.selector, state: args.state, timeoutMs: args.timeoutMs, ms: args.ms }),
    find: () => find(args._ || args.text),
    text: () => text(),
    url: () => url(),
    logs: () => logs(),
    network: () => network(),
    screenshot: () => screenshot({ fullPage: Boolean(args.fullPage) }),
    navigate: () => navigate(args.url || args._, { newTab: Boolean(args.newTab) }),
    tabs: () => tabs(args.switchTo != null ? { switchTo: args.switchTo } : {}),
    target: () => target(),
    release: () => release(),
    report: () => report(),
  };

  if (!command || !commands[command]) {
    console.error(`usage: driver.cjs <${Object.keys(commands).join("|")}> [key=value ...]`);
    process.exit(2);
  }

  commands[command]()
    .then((result) => {
      if (command === "report") console.log(result);
      else console.log(JSON.stringify(result, null, 2));
    })
    .catch((error) => {
      console.error(`FAILED: ${error && error.message ? error.message : error}`);
      process.exit(1);
    });
}
