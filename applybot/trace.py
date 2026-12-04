"""Flight recorder for company-site runs (Dec 4 2026).

Every step of a run keeps three things side by side, so a failure can be judged later WITHOUT anyone describing symptoms:
  1. what was really on the screen   -> NN.jpg (viewport) + the browser's own accessibility tree (aria)
  2. what the runner believed         -> our snapshot (kind, fields with values/required, buttons, errors)
  3. what the runner did about it     -> the log lines (decisions, fills, clicks, AI plans) written until the next look
`scripts/diagnose_site_runs.py` hands the last steps of a failed run to a strong model, which labels the failure:
perception (the runner misread the screen) / reasoning (it read it right but chose wrong) / action (the right action did not stick) /
blocker (CAPTCHA, closed, identity document) and names the general fix.

Folder: users/<id>/site_trace/<uid>/ ; kept 14 days (core/retention). APPLYBOT_NO_TRACE=1 turns it off. Values typed into fields stay
local (the folder is never sent anywhere except to the diagnosing model, which is only run by hand).
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import brain

ARIA_MAX = 14000     # characters of accessibility tree kept per step
SHOT_QUALITY = 55


def run_dir(uid: str) -> Path | None:
    if os.environ.get("APPLYBOT_NO_TRACE") == "1" or brain.MEM_DIR is None:
        return None
    d = Path(brain.MEM_DIR).parent / "site_trace" / re.sub(r"[^A-Za-z0-9._-]+", "_", uid or "job")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return d


def _our_view(snap: dict, kind: str) -> dict[str, Any]:
    """The runner's belief about the page, compact (what every decision was based on)."""
    return {
        "kind": kind,
        "title": (snap.get("title") or "")[:120],
        "fields": [{k: ("[hidden]" if k == "value" and (f.get("kind") == "password" or re.search(r"pass|otp|code|pin\b", str(f.get("label") or ""), re.I)) else f.get(k))
                    for k in ("id", "kind", "label", "required", "value", "options", "q_conf", "section", "entry") if f.get(k) not in (None, "", [])}
                   | ({"options": (f.get("options") or [])[:12]} if f.get("options") else {})
                   for f in snap.get("fields", [])[:60]],
        "buttons": [{"text": (b.get("text") or "")[:60], "disabled": bool(b.get("disabled"))} for b in snap.get("buttons", [])[:40]],
        "errors": [e[:200] for e in snap.get("errors", [])[:8]],
        "dialog": bool(snap.get("dialog")),
        "text": (snap.get("text") or "")[:1500],
    }


_SECRET_LINE = re.compile(r'^(\s*- textbox "[^"]*(pass|pwd|otp|one.time|verification code|access code|security code|\bpin\b|cvv|card number)[^"]*"):.*$',
                          re.I | re.M)


def redact(aria_text: str) -> str:
    """Values typed into password / code boxes never go into a trace (traces may be sent to a diagnosing model)."""
    return _SECRET_LINE.sub(r"\1: [hidden]", aria_text or "")


def aria(page) -> str:
    """The browser's own accessibility tree of the page (roles, accessible names, states like checked/expanded/selected, nesting).
    It is the ground truth the snapshot is compared with; the AI also sees it on a stuck page."""
    try:
        return redact(page.locator("body").aria_snapshot(timeout=3000))[:ARIA_MAX]
    except Exception as e:  # noqa: BLE001
        return f"(aria snapshot failed: {str(e)[:100]})"


class Recorder:
    def __init__(self, uid: str, job: dict):
        self.dir = run_dir(uid)
        self.n = 0
        self.t0 = time.time()
        self.log_mark = 0
        self.prev: dict[str, Any] | None = None
        if self.dir:
            try:   # a new run of the same job starts a fresh trace (old steps moved aside, one generation kept)
                old = list(self.dir.glob("*.json")) + list(self.dir.glob("*.jpg"))
                if old:
                    prev = self.dir / "previous"
                    if prev.exists():
                        for p in prev.iterdir():
                            p.unlink()
                    prev.mkdir(exist_ok=True)
                    for p in old:
                        p.replace(prev / p.name)
                (self.dir / "job.json").write_text(json.dumps({k: job.get(k) for k in ("uid", "url", "title", "company")} | {"started": time.strftime("%Y-%m-%d %H:%M:%S")},
                                                             ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass

    def step(self, page, snap: dict, kind: str, steps_log: list[str]) -> None:
        """Called once per look, right after the snapshot. Closes the previous step with the decisions logged since it."""
        if not self.dir:
            return
        try:
            self._close_prev(steps_log)
            self.n += 1
            name = f"{self.n:03d}"
            try:
                page.screenshot(path=str(self.dir / f"{name}.jpg"), type="jpeg", quality=SHOT_QUALITY, full_page=False, timeout=4000)
            except Exception:  # noqa: BLE001
                pass
            aria_txt = snap.get("aria") or aria(page)
            self.prev = {"n": self.n, "t": round(time.time() - self.t0, 1), "url": (snap.get("url") or "")[:300], "host": snap.get("host", ""),
                         "ours": _our_view(snap, kind), "aria": aria_txt}
            self.log_mark = len(steps_log)
        except Exception:  # noqa: BLE001   a recorder must never break a run
            pass

    def _close_prev(self, steps_log: list[str]) -> None:
        if not self.prev or not self.dir:
            return
        self.prev["did"] = [s[:400] for s in steps_log[self.log_mark:]][:80]
        try:
            (self.dir / f"{self.prev['n']:03d}.json").write_text(json.dumps(self.prev, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        self.prev = None

    def finish(self, result: tuple[str, str] | None, steps_log: list[str], error: str = "") -> None:
        if not self.dir:
            return
        try:
            self._close_prev(steps_log)
            (self.dir / "result.json").write_text(json.dumps({"status": (result or ("error", ""))[0], "detail": (result or ("", error))[1][:500],
                                                              "error": error[:500], "seconds": round(time.time() - self.t0, 1), "steps": self.n,
                                                              "ended": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
