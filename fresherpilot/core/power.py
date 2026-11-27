"""The system's ON / PAUSED switch (owner, Nov 24 2026: "an option in the UI to shut the system down and turn it on again; don't kill Chrome").

ON      everything works as usual.
PAUSED  no new work starts anywhere: board reading / fetch, cloud sync, the AI check, auto-apply (a running batch is stopped, its tabs close the
        normal way), live auto-apply, the company-site queue (a job already in its Chrome window finishes; no new one starts), contacts
        prefetch, archive. The web server keeps running so the page can turn the system back on with one click. Chrome is never closed.

The state is saved (logs/power.json): a restart / reboot comes back in the state you left it in, so a crash never silently resumes applying.
Every loop asks `is_on()` (cheap) or blocks in `wait_on()`; one place, so a new loop cannot forget its own pause rule.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
_PATH = ROOT / "logs" / "power.json"
_lock = threading.Lock()
_on = threading.Event()
_state: dict[str, Any] = {"on": True, "since": time.time(), "why": ""}
_hooks: list[Callable[[bool], Any]] = []


def _load() -> None:
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        _state.update(on=bool(data.get("on", True)), since=float(data.get("since") or time.time()), why=str(data.get("why") or ""))
    except (OSError, ValueError):
        pass
    (_on.set if _state["on"] else _on.clear)()


def _save() -> None:
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_state), encoding="utf-8")
        tmp.replace(_PATH)
    except OSError:
        pass


_load()


def is_on() -> bool:
    return _on.is_set()


def wait_on(timeout: float | None = None) -> bool:
    """Block while PAUSED (up to timeout). True = the system is on."""
    return _on.wait(timeout)


def sleep(seconds: float) -> None:
    """time.sleep that also waits while PAUSED (loops call this instead of time.sleep between rounds)."""
    time.sleep(seconds)
    while not _on.is_set():
        _on.wait(5)


def on_change(fn: Callable[[bool], Any]) -> None:
    """Called with the new state after every switch (used to stop a running auto-apply batch on pause)."""
    _hooks.append(fn)


def set_on(on: bool, why: str = "") -> dict[str, Any]:
    with _lock:
        changed = bool(on) != _state["on"]
        _state.update(on=bool(on), since=time.time() if changed else _state["since"], why=why or ("turned on" if on else "paused by you"))
        (_on.set if on else _on.clear)()
        _save()
    if changed:
        for fn in list(_hooks):
            try:
                fn(bool(on))
            except Exception:  # noqa: BLE001 — a hook never blocks the switch
                pass
    return status()


def status() -> dict[str, Any]:
    return {"on": _state["on"], "since": _state["since"], "why": _state["why"]}
