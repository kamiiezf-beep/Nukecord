# brave-bridge

Drive the operator's real Brave — same profile, same cookies, same logins — over
the DevTools protocol. No extension in the path.

## Why CDP and not the extension

The `opencode` extension relays through `chrome.debugger`, but its injected page
helpers reference a module-scope decoder alias that does not exist in the page
world, so `snapshot`, `click`, `type`, `press`, `hover`, `select`, `check`,
`drag`, `wait` and `upload` all throw `ReferenceError` as shipped. Its worker
also goes silent after any reload. Every capability it exposed is a thin wrapper
over CDP anyway.

## Access

Brave must be started with `--remote-debugging-port=9333`. The taskbar pin
carries it, so clicking Brave is enough.

```
C:\...\User Pinned\TaskBar\Brave.lnk
  args: --source-shortcut-location=taskbar --remote-debugging-port=9333 --restore-last-session
```

If Brave was started anywhere else, the debugger is gone:

```
node tools/brave-bridge/ensure-cdp.cjs
```

Three paths, all measured: `alive` (reports targets), `launched` (Brave not
running, ~1.0 s to drivable), `relaunched` (Brave up without the flag — restart
from the pin, reopen `working-set.json`).

## Files

| file | job |
|---|---|
| `cdp-driver.cjs` | the transport and the full action set |
| `rpc-entry.cjs` | one JSON in, one JSON out — shim for the bench server |
| `ensure-cdp.cjs` | guarantee the debugger is reachable |
| `launch-brave-debug.ps1` | relaunch Brave with the port open |
| `sweep.cjs` | 35-step proof against a known control surface |
| `demo.cjs` | one real task: search → open → read |
| `working-set.json` | tabs reopened after a restart |
| `server.cjs` | extension bridge + `/test` control surface (legacy) |
| `ws.cjs` | dependency-free RFC 6455 server (legacy) |
| `exec.cjs` | key=value CLI over the bridge (legacy) |

## Actions

`targets attach navigate snapshot text url click type press scroll select check
hover wait find screenshot console network dialog upload drag dismissDialogs report`

CLI: `node cdp-driver.cjs click text="Sign in"`

## From the bench server

`browser.run` is registered as an RPC namespace:

```
POST /api/rpc/browser/run
{"input":{"action":"click","params":"{\"text\":\"Sign in\"}"}}
→ {"output":{"ok":true,"action":"click","result":"{...}","error":"","steps":1,"log":"..."}}
```

`params` is a JSON string so the schema stays closed. The handler repairs a dead
debugger automatically once, then reports the failure.

## Things that will bite

- **Background tabs throttle input.** `Input.dispatchMouseEvent` queues for
  seconds and wheel events stall outright. `ensureSession()` calls
  `Page.bringToFront`; keep it there.
- **An open JS dialog blocks the renderer.** Every `Input.*` call queues behind
  it. `dismissDialogs()` runs on attach; to test one, fire the click without
  awaiting, wait ~700 ms, handle, then await.
- **Mouse events alone do not start an HTML5 drag.** Set
  `Input.setInterceptDrags`, read the payload off `Input.dragIntercepted`, then
  `Input.dispatchDragEvent` enter/over/drop. The page must set a
  `dataTransfer` payload on `dragstart` or the drop handler has nothing to read.
- **PowerShell strips quotes from argv.** Pass JSON base64 in
  `BENCH_PAYLOAD_B64`, never as a shell argument.

## Log

Every call appends `{n, at, action, args, ok, elapsed, detail}` to
`%TEMP%\opencode\cdp-driver.jsonl`.
