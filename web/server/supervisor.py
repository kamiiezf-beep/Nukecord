"""
supervisor.py — the part of the bench that keeps working when nobody is at it.

`tools/autopilot.py` runs a cycle, verifies it, heals it, and loops. What it
cannot do is survive its own death, and that is the only thing this module is
for. It owns four decisions:

    keep alive     a non-zero exit is a restart, not a stop
    back off       a quota wall is a lifeline to wait on, not a failure
    rotate egress  walk around a route that has gone cold
    resume         pick the cycle count back up from disk, not from zero

It is a pure state machine over a JSON file: `decide()` returns an action and
the server performs it. Nothing here spawns a process, so the whole thing can be
driven offline in a test with a fake clock.

    sup = Supervisor(path)
    sup.arm({"guild": "123", "bots": ["b1", "b2"], "channels": 120, ...})
    sup.decide(now=time.time(), running=False)   -> "spawn"
    sup.note_line("[AUTO] cycle 1 ok · ...")
    sup.note_exit(1)                             -> schedules a retry
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from pathlib import Path

# Attempt 1 fails -> wait 15s. The ladder tops out at ten minutes: long enough
# that a quota wall genuinely clears, short enough that a transient socket death
# does not park the bench for an hour.
BACKOFF = (0.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0)

# A cycle that hits the wall but still lands its pings is not a failure; the
# governor absorbed it. Above this many 429s in one cycle the supervisor starts
# looking for a different route on the next spawn.
QUOTA_PRESSURE = 40

# The two lines a cycle prints that the supervisor actually needs. The fleet
# summary carries the pings and the wall time; the verdict carries the pass.
# They arrive in that order, so the fleet line banks the numbers and the verdict
# spends them.
FLEET_RE = re.compile(
    r"^cycle (\d+) fleet \(([a-z-]+)\):\s*(\d+)/(\d+) clean\s*·\s*([\d,]+) pings"
    r"\s*·\s*([\d.]+) msg/s best\s*·\s*(\d+)s"
)
VERDICT_RE = re.compile(r"^cycle (\d+) (ok|NOT OK)")

# A guild that will not accept more channels reports the same shortfall every
# cycle. Two identical misses is a ceiling, not a fluke: lower the budget to what
# the guild actually takes and stop healing a wall that is not going to move.
CEILING_RE = re.compile(r"channels (\d+) < expected (\d+)")

MAX_HISTORY = 60

# A cycle that cannot verify is a retry, not progress. After this many in a row
# the supervisor stops rather than burning a guild it cannot read back.
MAX_FAILS = 6

# Crashes get retried, not abandoned: a shell restart, a socket that dies mid
# write, a token rotated under the fleet - none of those are the operator saying
# stop. Twenty attempts is the default because it covers a bad night without
# parking the bench forever; the spec can set another number, and 0 means one
# attempt with no retry at all.
DEFAULT_RETRIES = 20
RETRY_MAX = 200


def clamp_retries(value, default: int = DEFAULT_RETRIES) -> int:
    """Retries are counted in attempts and never negative.

    `1e400` is legal JSON and arrives as `inf`, where `int()` raises
    OverflowError rather than ValueError — one more shape of "not a number" that
    a two-name guard does not catch.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(0, min(RETRY_MAX, int(number)))


# Anything a stored number can be. `int("lots")` is ValueError, `int([1])` is
# TypeError, `int(inf)` is OverflowError; the readers below must not care which.
BAD_NUMBER = (TypeError, ValueError, OverflowError)


def _count(value, default: int = 0) -> int:
    """A stored count, whatever the file says it is.

    supervisor.json is written by this process, but it is still a file on disk:
    a hand edit, a save interrupted by a power cut, or a restored backup can put
    a string, a list or `inf` in a numeric field. Every reader took it raw, and
    one bad value turned every /api/state poll into a 500 for as long as the file
    stayed — a panel that cannot be opened, never mind repaired from the UI.
    """
    try:
        number = float(value)
    except BAD_NUMBER:
        return default
    if not math.isfinite(number):
        return default
    return int(number)


def _seconds(value, default: float = 0.0) -> float:
    """The same rule for the float fields: finite, or the default.

    A non-finite value is worse than a wrong one here. `json.dumps` writes
    `Infinity`/`NaN`, which is not JSON, so the browser's `res.json()` rejects
    the whole payload — one bad float blanks the entire panel rather than one
    meter.
    """
    try:
        number = float(value)
    except BAD_NUMBER:
        return default
    return number if math.isfinite(number) else default


def _rows(value) -> list[dict]:
    """A list of history rows, with the numbers in them made numbers.

    The panel formats these with `toLocaleString`, and a non-finite value is
    written as `Infinity` — which is not JSON, so the browser rejects the whole
    state payload over one bad row.
    """
    if not isinstance(value, list):
        return []
    rows: list[dict] = []
    for row in value:
        if not isinstance(row, dict):
            continue
        shaped = dict(row)
        for key in ("n", "pings", "wall"):
            if key in shaped:
                shaped[key] = _count(shaped[key])
        if "at" in shaped:
            shaped["at"] = _seconds(shaped["at"])
        rows.append(shaped)
    return rows[-MAX_HISTORY:]


def _mapping(value) -> dict:
    """A dict field, or an empty one. `last_cycle` is read with `.get`."""
    return dict(value) if isinstance(value, dict) else {}


def _cycle_shape(value) -> dict:
    """One cycle strip — the last one or the live one — safe to serialise."""
    row = _mapping(value)
    for key in ("n", "pings", "wall"):
        if key in row:
            row[key] = _count(row[key])
    if "at" in row:
        row["at"] = _seconds(row["at"])
    return row


def _spec_shape(value) -> dict:
    """The spec the readers assume: numbers that are numbers, lists that are lists.

    `spec` is the one field `_load`'s type check cannot police, because a dict of
    the right type can still hold a string where `progress()` does arithmetic.
    """
    spec = _mapping(value)
    for key in ("bot_count", "channels", "messages", "cycles", "retries"):
        if key in spec:
            spec[key] = _count(spec[key], 0)
    if "interval" in spec:
        spec["interval"] = _seconds(spec["interval"], 0.0)
    for key in ("bots", "egress"):
        if key in spec:
            spec[key] = [str(item) for item in spec[key]] if isinstance(spec[key], list) else []
    return spec


def _now() -> float:
    return time.time()


class Supervisor:
    def __init__(self, path: str | os.PathLike, emit=None) -> None:
        self.path = Path(path)
        self.emit = emit or (lambda text, level="info": None)
        self.state = self._load()

    # ------------------------------------------------------------- persistence
    def _blank(self) -> dict:
        return {
            "enabled": False,
            "spec": {},
            "cycles_done": 0,
            "cycles_ok": 0,
            "fails": 0,
            "cycles_target": 0,
            "pings_total": 0,
            "pings_cycle": 0,
            "last_cycle": {},
            "live_cycle": {},
            "ceiling": {},
            "restart": False,
            "history": [],
            "attempts": 0,
            "crashes": 0,
            "backoff_s": 0.0,
            "next_at": 0.0,
            "last_exit": None,
            "last_error": "",
            "quota_hits": 0,
            "run_pings": 0,
            "armed_at": 0.0,
            "updated_at": 0.0,
            "egress": {"pool": [], "index": 0, "rotations": 0},
            "log_path": "",
        }

    def _load(self) -> dict:
        state = self._blank()
        try:
            # utf-8-sig: Notepad's default "UTF-8" writes a BOM, and a plain
            # utf-8 read of that raises, which blanked the whole loop — counters,
            # target, spec — as if the file had never existed.
            stored = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return state
        if isinstance(stored, dict):
            for key, value in stored.items():
                if key not in state:
                    continue
                default = state[key]
                # A None default means "any scalar": last_exit is written as an
                # int and would otherwise be dropped on every reload, which made
                # a crashed run read as clean after a shell restart.
                if default is None or isinstance(value, type(default)):
                    state[key] = value
        # Top-level scalars are type-checked above; the containers are not, and
        # they are exactly where the readers do arithmetic. Shape them once,
        # here, so a damaged file is repaired on load instead of failing inside
        # a poll handler.
        state["spec"] = _spec_shape(state.get("spec"))
        state["history"] = _rows(state.get("history"))
        for key in ("last_cycle", "live_cycle", "ceiling"):
            state[key] = _mapping(state.get(key))
        egress = _mapping(state.get("egress"))
        pool = egress.get("pool")
        egress["pool"] = [str(item) for item in pool if str(item).strip()] if isinstance(pool, list) else []
        egress["index"] = _count(egress.get("index"))
        egress["rotations"] = _count(egress.get("rotations"))
        state["egress"] = egress
        # A restart of the shell must not resurrect a stale backoff window, and a
        # non-finite one would be written out as `Infinity` — not JSON, and the
        # browser rejects the whole payload over it.
        state["next_at"] = _seconds(state.get("next_at"), 0.0)
        state["backoff_s"] = _seconds(state.get("backoff_s"), 0.0)
        state["armed_at"] = _seconds(state.get("armed_at"), 0.0)
        if state.get("last_exit") is not None:
            state["last_exit"] = _count(state["last_exit"], 0)
        return state

    def save(self) -> None:
        self.state["updated_at"] = _now()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            self.emit(f"[SUP] could not persist state: {exc}", "warn")

    # ------------------------------------------------------------------ control
    def arm(self, spec: dict) -> dict:
        spec = dict(spec or {})
        target = int(spec.get("cycles") or 0)
        pool = spec.get("egress") or self._pool_from_env()
        # Arming is a new run, not a continuation of the last one. Without this
        # reset, a fresh "1 cycle" arm after a finished run saw cycles_ok >=
        # target and spawned with `--cycles 0` — an open-ended run the operator
        # never asked for. A panel restart resumes from disk without calling
        # arm(), so the resume path keeps its counters.
        self.reset_counters()
        self.state.update(
            {
                "enabled": True,
                "spec": spec,
                "cycles_target": max(0, target),
                "attempts": 0,
                "backoff_s": 0.0,
                "next_at": 0.0,
                "armed_at": _now(),
                "last_error": "",
                "run_pings": 0,
                "quota_hits": 0,
            }
        )
        self.state["egress"] = {
            "pool": [str(item) for item in pool if str(item).strip()],
            "index": int(self.state.get("egress", {}).get("index") or 0),
            "rotations": int(self.state.get("egress", {}).get("rotations") or 0),
        }
        self.save()
        route = self.route() or "direct"
        goal = (
            f"{self.state['cycles_target']} cycle{'s' if self.state['cycles_target'] != 1 else ''}"
            if target
            else "until stopped"
        )
        self.emit(f"[SUP] armed — {goal}, egress {route}", "good")
        return self.snapshot()

    def disarm(self, reason: str = "") -> dict:
        was = self.state.get("enabled")
        self.state.update({"enabled": False, "next_at": 0.0, "backoff_s": 0.0, "attempts": 0})
        self.save()
        if was:
            suffix = f" — {reason}" if reason else ""
            self.emit(f"[SUP] disarmed{suffix}", "warn")
        return self.snapshot()

    def set_target(self, cycles: int) -> dict:
        self.state["cycles_target"] = max(0, int(cycles))
        self.save()
        return self.snapshot()

    def retries(self) -> int:
        """How many crash retries before the bench gives up on this spec."""
        return clamp_retries((self.state.get("spec") or {}).get("retries"))

    def set_retries(self, count: int) -> dict:
        """Change the retry budget without re-arming the run."""
        spec = dict(self.state.get("spec") or {})
        spec["retries"] = clamp_retries(count)
        self.state["spec"] = spec
        self.save()
        self.emit(f"[SUP] retry budget set to {spec['retries']}", "info")
        return self.snapshot()

    def reset_counters(self) -> dict:
        self.state.update(
            {
                "cycles_done": 0,
                "cycles_ok": 0,
                "fails": 0,
                "pings_total": 0,
                "pings_cycle": 0,
                "run_pings": 0,
                "crashes": 0,
                "attempts": 0,
                # A counter block that keeps the last crash message reads as
                # "this run is still broken" after the operator cleared it.
                "last_error": "",
                "backoff_s": 0.0,
                "last_exit": None,
                "quota_hits": 0,
            }
        )
        self.state["history"] = []
        self.state["last_cycle"] = {}
        self.state["live_cycle"] = {}
        # A learned channel ceiling belongs to the guild the last run measured,
        # and a restart request belongs to the last spec. Neither may carry into
        # a new arm against a different guild.
        self.state["ceiling"] = {}
        self.state["restart"] = False
        self.save()
        return self.snapshot()

    # ------------------------------------------------------------------- egress
    def _pool_from_env(self) -> list[str]:
        raw = os.environ.get("NUKECORD_EGRESS", "")
        return [part.strip() for part in raw.split(",") if part.strip()]

    def route(self) -> str:
        egress = self.state.get("egress") or {}
        pool = egress.get("pool") or []
        if not pool:
            return ""
        return pool[int(egress.get("index") or 0) % len(pool)]

    def rotate(self) -> str:
        egress = self.state.get("egress") or {}
        pool = egress.get("pool") or []
        if len(pool) < 2:
            return self.route()
        egress["index"] = (int(egress.get("index") or 0) + 1) % len(pool)
        egress["rotations"] = int(egress.get("rotations") or 0) + 1
        self.state["egress"] = egress
        self.save()
        self.emit(f"[SUP] egress rotated to {self.route()}", "warn")
        return self.route()

    # ----------------------------------------------------------------- feedback
    def note_line(self, text: str) -> None:
        """Harvest the two facts the supervisor needs out of the child's stream."""
        low = text.lower()
        if " 429" in text or "429 " in text or "rate limit" in low or "throttl" in low:
            self.state["quota_hits"] = int(self.state.get("quota_hits") or 0) + 1

        body = text.split("]", 1)[-1].strip() if text.startswith("[AUTO]") else text
        if not body.startswith("cycle "):
            return

        fleet = FLEET_RE.match(body)
        if fleet:
            index, mode, clean, bots, pings, rate, wall = fleet.groups()
            pings_n = int(pings.replace(",", ""))
            self.state["pings_cycle"] = pings_n
            self.state["live_cycle"] = {
                "n": int(index),
                "mode": mode,
                "clean": int(clean),
                "bots": int(bots),
                "pings": pings_n,
                "rate": float(rate),
                "wall": int(wall),
            }
            self.save()
            return

        verdict = VERDICT_RE.match(body)
        if verdict:
            self._record_cycle(int(verdict.group(1)), verdict.group(2) == "ok", body)
            return

        miss = CEILING_RE.search(body)
        if miss:
            self._note_ceiling(int(miss.group(1)), int(miss.group(2)))

    def _note_ceiling(self, have: int, want: int) -> None:
        seen = self.state.get("ceiling") or {}
        count = _count(seen.get("seen")) + 1 if _count(seen.get("value"), -1) == have else 1
        self.state["ceiling"] = {"value": have, "seen": count, "want": want}
        if count < 2 or have <= 0:
            self.save()
            return
        spec = dict(self.state.get("spec") or {})
        if _count(spec.get("channels")) <= have:
            self.save()
            return
        spec["channels"] = have
        self.state["spec"] = spec
        self.state["ceiling"] = {}
        # The running autopilot already holds the old budget in its argv, so ask
        # the loop for one restart rather than waiting out every remaining cycle.
        self.state["restart"] = True
        self.save()
        self.emit(
            f"[SUP] guild ceiling learned — {have} channels is what this guild takes, "
            f"budget lowered from {want}",
            "warn",
        )

    def _record_cycle(self, index: int, ok: bool, rest: str) -> None:
        live = self.state.get("live_cycle") or {}
        pings = _count(live.get("pings")) or _count(self.state.get("pings_cycle"))
        self.state["cycles_done"] = _count(self.state.get("cycles_done")) + 1
        if ok:
            self.state["cycles_ok"] = _count(self.state.get("cycles_ok")) + 1
            self.state["fails"] = 0
        else:
            self.state["fails"] = _count(self.state.get("fails")) + 1
        self.state["pings_total"] = _count(self.state.get("pings_total")) + pings
        self.state["last_cycle"] = {
            "n": index,
            "ok": ok,
            "pings": pings,
            "wall": _count(live.get("wall")),
            "mode": live.get("mode") or "",
            "at": _now(),
            "detail": rest[:160],
        }
        history = _rows(self.state.get("history"))
        history.append({"n": index, "ok": ok, "pings": pings, "at": _now()})
        self.state["history"] = history[-MAX_HISTORY:]
        self.state["live_cycle"] = {}
        self.state["pings_cycle"] = 0
        self.save()

    def note_pings(self, total: int) -> None:
        """The live in-cycle ping count, straight off the metrics parser."""
        self.state["pings_cycle"] = max(0, _count(total))
        self.state["run_pings"] = max(_count(self.state.get("run_pings")), _count(total))

    def note_spawn(self, remaining: int) -> None:
        self.state["run_pings"] = 0
        self.state["pings_cycle"] = 0
        self.state["next_at"] = 0.0
        self.save()
        target = self.state.get("cycles_target") or 0
        if target:
            self.emit(f"[SUP] spawning — {remaining} of {target} cycles left", "info")
        else:
            self.emit("[SUP] spawning — open-ended run", "info")

    def note_exit(self, code: int, stopped: bool = False) -> None:
        # Windows reports a killed process as unsigned 4294967295. Stored raw it
        # reads as a nonsense exit code in the panel, so normalise to the signed
        # value the process actually died with.
        code = _count(code)
        if code > 2 ** 31 - 1:
            code -= 2 ** 32
        self.state["last_exit"] = int(code)
        # A hand-edited spec can put a string here, and this line runs on every
        # exit — the one moment the supervisor most needs to keep its head.
        interval = _seconds((self.state.get("spec") or {}).get("interval"), 0.0) or 120.0
        now = _now()

        if stopped:
            # Pressing Stop is an answer, not a crash. It must not burn an
            # attempt, arm a backoff, or promise a cycle the operator just ended.
            self.state["attempts"] = 0
            self.state["backoff_s"] = 0.0
            self.state["next_at"] = 0.0
            self.state["last_error"] = ""
            self.save()
            self.emit("[SUP] stopped by hand — supervisor idle", "warn")
            return

        if self.state.get("restart_pending"):
            # We killed it on purpose to apply a corrected budget. That is not a
            # crash, so it must not burn an attempt or a backoff slot.
            self.state["restart_pending"] = False
            self.state["attempts"] = 0
            self.state["backoff_s"] = 0.0
            self.state["next_at"] = 0.0
            self.save()
            return

        if code == 0:
            self.state["attempts"] = 0
            self.state["backoff_s"] = 0.0
            self.state["last_error"] = ""
            if not self.state.get("enabled"):
                # A run started by hand is not the supervisor's cycle. Nothing
                # follows it, so promising a next cycle would be a lie in the log.
                self.state["next_at"] = 0.0
                self.save()
                self.emit("[SUP] clean exit — supervisor idle", "good")
                return
            self.state["next_at"] = now + interval
            self.save()
            self.emit(f"[SUP] clean exit — next cycle in {interval:.0f}s", "good")
            return

        attempts = _count(self.state.get("attempts")) + 1
        self.state["attempts"] = attempts
        self.state["crashes"] = _count(self.state.get("crashes")) + 1
        budget = self.retries()

        if attempts > budget:
            # The bench stops here rather than crash-looping a guild forever.
            # One line, the exit code, and the count - the traceback is already
            # in the log above it.
            self.state["backoff_s"] = 0.0
            self.state["next_at"] = 0.0
            self.state["last_error"] = (
                f"exit {code} · {budget} retr{'y' if budget == 1 else 'ies'} spent"
            )
            self.state["enabled"] = False
            self.save()
            self.emit(
                f"[SUP] giving up after {budget} retr{'y' if budget == 1 else 'ies'}"
                f" — exit {code}, last error in the log",
                "bad",
            )
            return

        backoff = BACKOFF[min(attempts, len(BACKOFF) - 1)]
        self.state["backoff_s"] = backoff
        self.state["next_at"] = now + backoff
        self.state["last_error"] = f"exit {code}"

        wall = int(self.state.get("quota_hits") or 0) >= QUOTA_PRESSURE
        if wall:
            self.state["last_error"] = f"exit {code} · quota wall ({self.state['quota_hits']} 429s)"
            self.state["quota_hits"] = 0
            self.rotate()
        if not self.state.get("enabled"):
            self.state["next_at"] = 0.0
            self.save()
            self.emit(f"[SUP] exit {code} — supervisor idle", "warn")
            return
        self.save()
        self.emit(
            f"[SUP] exit {code} — retry {attempts}/{budget} in {backoff:.0f}s"
            + (" after rotating egress" if wall else ""),
            "warn",
        )

    # ----------------------------------------------------------------- decision
    def decide(self, now: float | None = None, running: bool = False) -> str:
        """What the server should do this tick. Pure apart from the save."""
        now = _now() if now is None else now
        if not self.state.get("enabled"):
            return "idle"
        if running:
            return "running"
        if _count(self.state.get("fails")) >= MAX_FAILS:
            self.disarm(f"{MAX_FAILS} unverified cycles in a row")
            return "done"
        target = _count(self.state.get("cycles_target"))
        if target and _count(self.state.get("cycles_ok")) >= target:
            self.disarm("target reached")
            return "done"
        if now < _seconds(self.state.get("next_at")):
            return "waiting"
        return "spawn"

    def remaining(self) -> int:
        target = _count(self.state.get("cycles_target"))
        if not target:
            return 0
        return max(0, target - _count(self.state.get("cycles_ok")))

    # ----------------------------------------------------------------- progress
    def progress(self, live: dict | None = None) -> dict:
        live = live or {}
        spec = self.state.get("spec") or {}
        target = _count(self.state.get("cycles_target"))
        done = _count(self.state.get("cycles_ok"))
        fails = _count(self.state.get("fails"))
        bots = max(1, _count(spec.get("bot_count")) or len(spec.get("bots") or []) or 1)
        channels = max(1, _count(spec.get("channels")) or 1)
        messages = max(1, _count(spec.get("messages")) or 1)
        # bots x channels x messages is only the ping count for the guild shape.
        # A DM flood or a webhook cycle lands a completely different number, so
        # when the last cycle measured one, that measurement beats the product.
        last = self.state.get("last_cycle") or {}
        measured = _count(last.get("pings"))
        per_cycle = measured or bots * channels * messages

        live_cycle = self.state.get("live_cycle") or {}
        if _count(live_cycle.get("pings")):
            # The fleet summary already landed: this is a measured number, not
            # an estimate, so use it even though the cycle is not finished.
            in_cycle = min(per_cycle, _count(live_cycle.get("pings")))
            # 0.9 ceiling: the fleet phase is not the cycle. Verification and a
            # possible heal still have to land before this counts as done.
            fraction = min(0.9, in_cycle / per_cycle) if per_cycle else 0.0
        elif live.get("running") and live.get("started"):
            # No numbers yet. Estimate against the last cycle's wall clock and
            # cap below 1 so the bar never claims a cycle that has not verified.
            wall = _count((self.state.get("last_cycle") or {}).get("wall")) or 90
            elapsed = max(0.0, _now() - _seconds(live["started"]))
            fraction = min(0.9, elapsed / wall) * 0.85
            in_cycle = int(fraction * per_cycle)
        else:
            in_cycle = 0
            fraction = 0.0

        if target:
            raw = (done + fraction) / target
            pct = max(0.0, min(100.0, raw * 100.0))
            counter = f"{done}/{target} cycles"
        else:
            pct = max(0.0, min(100.0, fraction * 100.0))
            counter = f"cycle {_count(self.state.get('cycles_done')) + 1}"

        pieces = [counter, f"{pct:.0f}%", f"{_count(self.state.get('pings_total')):,} pings"]
        if fails:
            pieces.append(f"{fails} retry" if fails == 1 else f"{fails} retries")
        elif live_cycle.get("mode"):
            pieces.append(str(live_cycle["mode"]))
        elif last:
            pieces.append(f"last {_count(last.get('pings')):,}")
        line = " · ".join(pieces)

        return {
            "done": done,
            "attempts": _count(self.state.get("cycles_done")),
            "fails": fails,
            "target": target,
            "pct": round(pct, 1),
            "counter": counter,
            "line": line,
            "per_cycle": per_cycle,
            "in_cycle": in_cycle,
            "pings_total": _count(self.state.get("pings_total")),
            "next_move": self.next_move(live),
        }

    # ---------------------------------------------------------------- next move
    def next_move(self, live: dict | None = None) -> str:
        live = live or {}
        enabled = bool(self.state.get("enabled"))
        now = _now()

        if not enabled:
            target = _count(self.state.get("cycles_target"))
            error = self.state.get("last_error") or ""
            if "retries spent" in error or "retry spent" in error:
                budget = self.retries()
                return (f"{budget} retr{'y' if budget == 1 else 'ies'} spent"
                        " — fix the crash, then re-arm")
            if target and _count(self.state.get("cycles_ok")) >= target:
                return "target reached — raise the cycle target to keep going"
            if _count(self.state.get("fails")) >= MAX_FAILS:
                return "stopped on repeated failures — read the first NOT OK line, then re-arm"
            if _count(self.state.get("cycles_done")) and not live.get("running"):
                return "arm the supervisor to keep cycling while you're away"
            return "pick a server, then arm the supervisor"

        if live.get("running"):
            left = self._eta(live)
            if left:
                return f"nothing to do — cycle lands in ~{left}s"
            return "nothing to do — a cycle is in flight"

        if self.state.get("last_exit") not in (None, 0):
            wait = max(0.0, _seconds(self.state.get("next_at")) - now)
            if wait > 0:
                attempt = _count(self.state.get("attempts"))
                return (f"waiting {wait:.0f}s, retry {attempt}/{self.retries()}"
                        f" — {self.state.get('last_error')}")
            if _count(self.state.get("attempts")) >= len(BACKOFF) - 1:
                return "repeated crashes — read the first traceback in the log"

        wait = max(0.0, _seconds(self.state.get("next_at")) - now)
        if wait > 0:
            return f"next cycle in {wait:.0f}s — leave it running"

        if not (self.state.get("spec") or {}).get("bots"):
            return "no bots selected — pick at least one on Deploy"
        return "spawning the next cycle"

    def _eta(self, live: dict) -> int:
        started = _seconds(live.get("started"))
        pings = _count(live.get("pings"))
        if not started or pings <= 0:
            return 0
        last = self.state.get("last_cycle") or {}
        history = _rows(self.state.get("history"))
        if not any(_count(item.get("pings")) for item in history):
            return 0
        elapsed = max(1.0, _now() - started)
        rate = pings / elapsed
        remaining = max(0, _count(last.get("pings")) - pings)
        return int(remaining / rate) if rate > 0 and remaining else 0

    # ---------------------------------------------------------------- snapshot
    def snapshot(self, live: dict | None = None) -> dict:
        live = live or {}
        spec = self.state.get("spec") or {}
        now = _now()
        egress = self.state.get("egress") or {}
        next_at = _seconds(self.state.get("next_at"))
        return {
            "enabled": bool(self.state.get("enabled")),
            "spec": spec,
            "cycles_done": _count(self.state.get("cycles_done")),
            "cycles_ok": _count(self.state.get("cycles_ok")),
            "fails": _count(self.state.get("fails")),
            "cycles_target": _count(self.state.get("cycles_target")),
            "remaining": self.remaining(),
            "attempts": _count(self.state.get("attempts")),
            "crashes": _count(self.state.get("crashes")),
            "retries": self.retries(),
            "backoff_s": _seconds(self.state.get("backoff_s")),
            "retry_in": max(0.0, next_at - now),
            "last_exit": self.state.get("last_exit"),
            "last_error": self.state.get("last_error") or "",
            "last_cycle": _cycle_shape(self.state.get("last_cycle")),
            "live_cycle": _cycle_shape(self.state.get("live_cycle")),
            "history": _rows(self.state.get("history")),
            "egress": {
                "route": self.route() or "direct",
                "pool": len((egress.get("pool") if isinstance(egress, dict) else None) or []),
                "rotations": _count(egress.get("rotations") if isinstance(egress, dict) else 0),
            },
            "armed_at": _seconds(self.state.get("armed_at")),
            "progress": self.progress(live),
        }
