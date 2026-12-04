"""Per-job attempt ledger with typed outcomes and retry budgets (Nov 24 2026 root-cause fix).

Before: progress lived in two booleans and history strings, outcomes were free text (150 "other"), and nothing remembered that OUR earlier
attempt was refused, so a job rejected as "incomplete" was retried 7+ times (each Apply click uses one of Naukri's daily slots) and the
board's later "Applied" marker was recorded as applied.

    record(uid, code, detail)   code in CODES; kept per job (last 8)
    get(uid)                    {"n", "codes", "rejected", "unverified", "last_at", ...}
    allowed(uid) -> (bool, why) the retry budget: may an automatic run try this job again now?
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

CODES = {
    "applied": "applied (proof stored)",
    "unverified": "the board showed no proof it went through",
    "rejected_incomplete": "the board refused it as incomplete",
    "external_redirect": "the board sent it to the company's own site",
    "closed": "the posting is closed",
    "needs_you": "a question / sign-in / CAPTCHA only you can do",
    "answer_not_committed": "an answer did not stay in the form",
    "modal_unknown": "an unknown window was open",
    "quota": "the board's daily limit",
    "stuck": "no progress",
    "other": "other",
}
# how many automatic tries a job gets per code, and the wait before the next one
# needs_you (sign-in wall, CAPTCHA, a question only you can answer) is never retried automatically: a retry hits the same wall, and
# repeated sign-ins can lock the portal account (Nov 24 audit: one Amazon job had 14 runs in 2 days).
# signin_budget: the portal's day budget of sign-ins / code mails ran out (Dec 4 audit: 20 of 32 sign-in failures were THIS, not a real wall,
# and "needs_you" banned those jobs for good): one more try after the 24 h ledger window.
BUDGET = {"needs_you": (0, 0), "signin_budget": (1, 25 * 3600), "rejected_incomplete": (1, 6 * 3600), "unverified": (1, 4 * 3600), "answer_not_committed": (1, 2 * 3600),
          "stuck": (2, 2 * 3600), "modal_unknown": (2, 2 * 3600), "other": (2, 3600)}

_lock = threading.Lock()
_cache: dict[str, Any] = {"path": None, "data": None}


def _path():
    from fresherpilot.core import users

    return users.path("apply_attempts.json")


def _load() -> dict[str, Any]:
    p = _path()
    if _cache["path"] == str(p) and _cache["data"] is not None:
        return _cache["data"]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    _cache.update(path=str(p), data=data)
    return data


def _save(data: dict[str, Any]) -> None:
    from fresherpilot.core import users

    if len(data) > 4000:   # keep the newest 3000 jobs
        for uid in sorted(data, key=lambda u: data[u].get("last_at", 0))[:len(data) - 3000]:
            data.pop(uid, None)
    users.write_atomic(_path(), json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def record(uid: str, code: str, detail: str = "") -> dict[str, Any]:
    if not uid:
        return {}
    code = code if code in CODES else "other"
    with _lock:
        data = _load()
        e = data.setdefault(uid, {"n": 0, "codes": [], "rejected": 0, "unverified": 0})
        e["n"] += 1
        e["codes"] = (e["codes"] + [[code, int(time.time()), (detail or "")[:140]]])[-8:]
        if code == "rejected_incomplete":
            e["rejected"] += 1
        if code == "unverified":
            e["unverified"] += 1
        e["last_at"] = time.time()
        _save(data)
        return dict(e)


def get(uid: str) -> dict[str, Any]:
    with _lock:
        return dict(_load().get(uid) or {})


def last_code(uid: str) -> str:
    codes = get(uid).get("codes") or []
    return codes[-1][0] if codes else ""


def allowed(uid: str, now: float | None = None) -> tuple[bool, str]:
    """May an AUTOMATIC run try this job now? (a job you pick by hand always runs)."""
    e = get(uid)
    codes = e.get("codes") or []
    if not codes:
        return True, ""
    code, at = codes[-1][0], codes[-1][1]
    if code in ("applied", "closed", "external_redirect", "quota"):
        return code == "quota" and (now or time.time()) - at > 14 * 3600, CODES[code]
    tries, wait = BUDGET.get(code, (2, 3600))
    same = sum(1 for c in codes if c[0] == code)
    if same > tries:
        return False, f"{CODES.get(code, code)} ({same} times): left for you"
    if (now or time.time()) - at < wait:
        return False, f"{CODES.get(code, code)}: next try after {int((wait - ((now or time.time()) - at)) / 60)} min"
    return True, ""


def classify_detail(event: str, detail: str) -> str:
    """Typed code for an outcome the extension reported as text (old reasons keep working)."""
    import re

    d = (detail or "").lower()
    if event == "applied":
        return "applied"
    # the BROWSER tab/window closed (often after you applied by hand): never "the posting is closed" (Nov 26: 3 good jobs were
    # blocked for good because "tab closed" matched the closed-posting rule)
    if re.search(r"\b(tab|window) (was )?closed|no current window|no tab with id", d):
        return "other"
    for code, rx in (("rejected_incomplete", r"not accepted|incomplete"), ("external_redirect", r"company'?s? (own )?(site|website)|external redirect|showacp"),
                     ("unverified", r"unverified|no proof|not confirmed"), ("closed", r"no longer accepting|closed|removed|expired|not found|about:blank#blocked|link is empty"),
                     ("quota", r"daily limit|easy apply limit"), ("signin_budget", r"(sign-in|code-mail) budget .{0,30}used up"), ("needs_you", r"sign in|captcha|security check|needs you|answer:"),
                     ("stuck", r"no progress|same click|too many steps|stuck|took over"), ("modal_unknown", r"unknown window|modal")):
        if re.search(rx, d):
            return code
    return "other"
