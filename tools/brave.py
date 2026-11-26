"""
brave.py — drive the user's installed Brave over CDP.

The in-app browser tools are Chromium inside OpenCode; this is the real Brave
binary with a throwaway profile, so a live test cannot touch the operator's
logged-in session or bookmarks. Everything here is CDP over the DevTools
WebSocket: no Playwright, no Selenium, no driver download.

    python tools/brave.py open https://example.com
    python tools/brave.py snap
    python tools/brave.py eval "document.title"
    python tools/brave.py shot out.png
    python tools/brave.py close

The session is remembered in %TEMP%/opencode/brave_session.json so each verb
attaches to the browser the previous one launched. Pass --headless to run
without a window; the default is headed so the operator can watch.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import websockets

BRAVE_CANDIDATES = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    / "BraveSoftware/Brave-Browser/Application/brave.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    / "BraveSoftware/Brave-Browser/Application/brave.exe",
    Path(os.environ.get("LOCALAPPDATA", ""))
    / "BraveSoftware/Brave-Browser/Application/brave.exe",
]

TEMP = Path(os.environ.get("TEMP", os.environ.get("TMP", "."))) / "opencode"
STATE = TEMP / "brave_session.json"
PROFILE = TEMP / "brave_profile"
PORT = int(os.environ.get("BRAVE_CDP_PORT", "9333"))

DEFAULT_TIMEOUT = 20.0


def find_brave() -> Path:
    for candidate in BRAVE_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise SystemExit("brave.exe not found in the usual install locations")


def http_json(path: str) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=3) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_for_port(timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return http_json("/json/version")
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(0.2)
    raise SystemExit(f"Brave did not expose a DevTools port on {PORT}: {last}")


class Session:
    """One CDP connection to one page target."""

    def __init__(self, ws, loop: asyncio.AbstractEventLoop) -> None:
        self.ws = ws
        self.loop = loop
        self._id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self.events: list[dict] = []
        self._reader = loop.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                else:
                    self.events.append(msg)
        except websockets.ConnectionClosed:
            pass

    async def send(self, method: str, params: dict | None = None,
                   timeout: float = DEFAULT_TIMEOUT) -> dict:
        self._id += 1
        mid = self._id
        fut = self.loop.create_future()
        self._pending[mid] = fut
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        try:
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise SystemExit(f"{method} timed out after {timeout:.0f}s")
        if "error" in msg:
            raise SystemExit(f"{method}: {msg['error'].get('message')}")
        return msg.get("result", {})

    async def eval(self, expression: str, timeout: float = DEFAULT_TIMEOUT):
        res = await self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": True,
            },
            timeout,
        )
        if res.get("exceptionDetails"):
            detail = res["exceptionDetails"]
            text = detail.get("exception", {}).get("description") or detail.get("text")
            raise SystemExit(f"JS error: {text}")
        return res.get("result", {}).get("value")

    async def wait_load(self, timeout: float = DEFAULT_TIMEOUT) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = await self.eval("document.readyState")
            if state == "complete":
                return
            await asyncio.sleep(0.15)
        raise SystemExit("page did not finish loading")

    async def wait_text(self, text: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        expr = (
            "document.body ? document.body.innerText.toLowerCase()"
            ".includes(%s) : false" % json.dumps(text.lower())
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if await self.eval(expr):
                return
            await asyncio.sleep(0.2)
        raise SystemExit(f"text never appeared: {text!r}")

    async def close(self) -> None:
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)
        await self.ws.close()


async def connect() -> Session:
    if not STATE.is_file():
        raise SystemExit("no live session — run `python tools/brave.py open <url>` first")
    info = json.loads(STATE.read_text(encoding="utf-8"))
    loop = asyncio.get_running_loop()
    ws = await websockets.connect(info["ws"], max_size=64 * 1024 * 1024)
    return Session(ws, loop)


async def new_target(url: str) -> str:
    """Create a page target on the browser endpoint, return its ws URL."""
    version = wait_for_port()
    loop = asyncio.get_running_loop()
    browser = await websockets.connect(version["webSocketDebuggerUrl"],
                                       max_size=64 * 1024 * 1024)
    session = Session(browser, loop)
    try:
        created = await session.send("Target.createTarget", {"url": url})
        target_id = created["targetId"]
        for _ in range(60):
            try:
                target = http_json(f"/json/list")
            except OSError:
                await asyncio.sleep(0.2)
                continue
            for entry in target:
                if entry.get("id") == target_id and entry.get("webSocketDebuggerUrl"):
                    return entry["webSocketDebuggerUrl"]
            await asyncio.sleep(0.2)
        raise SystemExit("page target never appeared")
    finally:
        await session.close()


def launch(url: str, headless: bool) -> dict:
    exe = find_brave()
    PROFILE.mkdir(parents=True, exist_ok=True)
    args = [
        str(exe),
        f"--remote-debugging-port={PORT}",
        f"--user-data-dir={PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,MediaRouter",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-extensions",
        url,
    ]
    if headless:
        args.insert(1, "--headless=new")
    proc = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    version = wait_for_port()
    return {"pid": proc.pid, "exe": str(exe), "version": version.get("Browser")}


def cmd_open(args) -> int:
    if STATE.is_file():
        try:
            info = json.loads(STATE.read_text(encoding="utf-8"))
            http_json("/json/version")
            print(f"session already live on port {PORT} — pid {info.get('pid')}")
            asyncio.run(_open_page(args.url))
            return 0
        except (SystemExit, OSError, json.JSONDecodeError):
            STATE.unlink(missing_ok=True)

    info = launch(args.url, args.headless)
    ws = asyncio.run(new_target(args.url))
    info["ws"] = ws
    STATE.write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(f"brave {info['version']} · pid {info['pid']} · port {PORT}")
    print(f"url  {args.url}")
    print(f"state {STATE}")
    return 0


async def _open_page(url: str) -> None:
    session = await connect()
    try:
        await session.send("Page.navigate", {"url": url})
        await asyncio.sleep(0.3)
        await session.wait_load()
        print(f"url  {await session.eval('location.href')}")
    finally:
        await session.close()


def cmd_snap(args) -> int:
    async def run():
        session = await connect()
        try:
            await session.wait_load()
            data = await session.eval(
                """
                (() => {
                  const out = {title: document.title, url: location.href,
                               headings: [], links: [], inputs: [], buttons: [], text: ''};
                  document.querySelectorAll('h1,h2,h3').forEach(h =>
                    out.headings.push({tag: h.tagName, text: h.innerText.trim().slice(0,120)}));
                  document.querySelectorAll('a[href]').forEach((a, i) => {
                    if (i < 60) out.links.push({text: a.innerText.trim().slice(0,80),
                                                href: a.getAttribute('href')});
                  });
                  document.querySelectorAll('input,textarea,select').forEach(el =>
                    out.inputs.push({tag: el.tagName, type: el.type || '',
                                     name: el.name || '', id: el.id || '',
                                     placeholder: el.placeholder || ''}));
                  document.querySelectorAll('button,[role=button]').forEach((b, i) => {
                    if (i < 40) out.buttons.push(b.innerText.trim().slice(0,60));
                  });
                  out.text = document.body ? document.body.innerText.slice(0, 3000) : '';
                  return out;
                })()
                """
            )
            print(json.dumps(data, indent=2, ensure_ascii=False))
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_eval(args) -> int:
    async def run():
        session = await connect()
        try:
            value = await session.eval(args.expression, args.timeout)
            if isinstance(value, (dict, list)):
                print(json.dumps(value, indent=2, ensure_ascii=False))
            else:
                print(value)
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_click(args) -> int:
    expr = f"""
    (() => {{
      const el = document.querySelector({json.dumps(args.selector)});
      if (!el) return 'missing';
      el.scrollIntoView({{block: 'center'}});
      el.click();
      return 'clicked';
    }})()
    """
    async def run():
        session = await connect()
        try:
            print(await session.eval(expr))
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_fill(args) -> int:
    expr = f"""
    (() => {{
      const el = document.querySelector({json.dumps(args.selector)});
      if (!el) return 'missing';
      const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
      setter.call(el, {json.dumps(args.value)});
      el.dispatchEvent(new Event('input', {{bubbles: true}}));
      el.dispatchEvent(new Event('change', {{bubbles: true}}));
      return 'filled';
    }})()
    """
    async def run():
        session = await connect()
        try:
            print(await session.eval(expr))
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_wait(args) -> int:
    async def run():
        session = await connect()
        try:
            await session.wait_text(args.text, args.timeout)
            print(f"found {args.text!r}")
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_shot(args) -> int:
    async def run():
        session = await connect()
        try:
            await session.wait_load()
            result = await session.send(
                "Page.captureScreenshot",
                {"format": "png", "captureBeyondViewport": args.full},
            )
            out = Path(args.path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(base64.b64decode(result["data"]))
            print(f"{out.resolve()} ({out.stat().st_size:,} bytes)")
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_console(args) -> int:
    async def run():
        session = await connect()
        try:
            await session.send("Runtime.enable")
            await asyncio.sleep(args.seconds)
            msgs = [
                e["params"]["args"][0].get("value")
                for e in session.events
                if e.get("method") == "Runtime.consoleAPICalled" and e["params"].get("args")
            ]
            print(json.dumps(msgs[-40:], indent=2, ensure_ascii=False))
        finally:
            await session.close()
    asyncio.run(run())
    return 0


def cmd_close(args) -> int:
    info = json.loads(STATE.read_text(encoding="utf-8")) if STATE.is_file() else {}
    pid = info.get("pid")
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    STATE.unlink(missing_ok=True)
    print(f"closed pid {pid}" if pid else "nothing to close")
    return 0


def cmd_status(args) -> int:
    if not STATE.is_file():
        print("no session")
        return 1
    info = json.loads(STATE.read_text(encoding="utf-8"))
    try:
        version = http_json("/json/version")
    except OSError:
        print(f"stale session — port {PORT} is dead")
        return 1
    print(json.dumps({**info, "browser": version.get("Browser")}, indent=2))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="brave.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("open", help="launch Brave and open a URL")
    p.add_argument("url")
    p.add_argument("--headless", action="store_true")
    p.set_defaults(func=cmd_open)

    sub.add_parser("status", help="show the live session").set_defaults(func=cmd_status)
    sub.add_parser("snap", help="page structure + text").set_defaults(func=cmd_snap)

    p = sub.add_parser("eval", help="run JS in the page")
    p.add_argument("expression")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("click", help="click the first match")
    p.add_argument("selector")
    p.set_defaults(func=cmd_click)

    p = sub.add_parser("fill", help="set an input's value and fire events")
    p.add_argument("selector")
    p.add_argument("value")
    p.set_defaults(func=cmd_fill)

    p = sub.add_parser("wait", help="wait for text to appear")
    p.add_argument("text")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser("shot", help="screenshot to a file")
    p.add_argument("path")
    p.add_argument("--full", action="store_true")
    p.set_defaults(func=cmd_shot)

    p = sub.add_parser("console", help="dump console messages")
    p.add_argument("--seconds", type=float, default=3.0)
    p.set_defaults(func=cmd_console)

    sub.add_parser("close", help="kill the session").set_defaults(func=cmd_close)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
