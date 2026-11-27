"""The ONE place that may say a job-board application went through (Nov 24 2026 root-cause fix).

Before: seven code paths could report "applied" (an AI "done", a page TITLE, "the Send button is gone", "any page after Submit", an "Applied"
marker in the middle of our own failed flow...). A false "applied" removes the job from every queue for good, so the job was lost. Now:

    confirmed(source, snap, attempt) -> Evidence | None   positive proof on THIS page that the board accepted the application
    rejected(source, snap)           -> str               the board refused it ("incomplete information") -> typed failure, never applied
    external(source, snap)           -> bool              the board sent us to the company's own site (Naukri showAcp): not an application
    prior_marker(snap, attempt)      -> Evidence | None   "Applied 2d ago" seen BEFORE we pressed anything, and no earlier attempt of ours failed

Anything else is UNVERIFIED: the job is parked/retried later, never marked applied. An AI may propose "done"; only these functions decide.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any

REJECTED = re.compile(
    r"(?:application|it) (?:was|has been|is) not (?:been )?accepted|not accepted due to|incomplete (?:information|mandatory|details|application)|"
    r"(?:answer|complete) (?:all )?(?:the )?(?:mandatory|required) questions|mandatory questions? (?:are|is) (?:not )?(?:answered|incomplete|pending)|"
    r"could not (?:be )?submit(?:ted)?|submission failed|failed to (?:submit|apply)|unable to (?:submit|apply)", re.I)

# Per board: what the board itself shows when it took the application. Matched on the dialog text or the top of the page, never on a
# title alone. Naukri: 'Applied to "<title>"' (maintained open-source bots use the same proof); its "Apply Confirmation" page title is
# shown for refusals too, so it is NOT proof.
_SENT = {
    "LinkedIn": re.compile(r"your application was sent|application sent|application submitted\s*(?:now|\d+\s*\w+\s+ago)?|you applied\b", re.I),
    "Indeed": re.compile(r"your application has been submitted|application submitted|you(?:'ve| have) applied|application sent", re.I),
    "Naukri": re.compile(r"applied to\s*[\"“'‘]|you have successfully applied|successfully applied|applied successfully|application (?:has been )?(?:sent|submitted) successfully", re.I),
    "Internshala": re.compile(r"application (?:has been )?(?:submitted|sent)(?: successfully)?|applied successfully|successfully applied|you have (?:successfully )?applied|already applied", re.I),
    "Wellfound": re.compile(r"application (?:sent|submitted)|you applied|applied\s*✓", re.I),
    "Form": re.compile(r"your response has been recorded|response (?:has been |was )?(?:recorded|submitted)|thanks for (?:submitting|filling)|form (?:was |has been )?submitted", re.I),
}
_GENERIC = re.compile(
    r"application (?:has been |was )?(?:successfully )?(?:submitted|sent|received)|thank(?:s| you) for (?:applying|your application)|"
    r"successfully applied|you(?:'ve| have) (?:successfully )?applied|we(?:'ve| have) received your application|your application was sent", re.I)
_APPLIED_BTN = re.compile(r"^(?:✓\s*)?(?:already\s+)?applied(?:\s*✓)?(?:\s+\d+\s*\w+\s+ago|\s+on\s+.{1,15})?$|^application\s+(?:already\s+)?(?:sent|submitted)$", re.I)
_PRIOR_TEXT = re.compile(r"you(?:'ve| have) already applied|already applied (?:to|for) this|you applied \d+\s*\w+ ago|applied on \d{1,2}[ /-]\w{2,9}|"
                         r"application (?:already )?(?:sent|submitted) on|application submitted\s+\d+\s*\w+\s+ago|\bapplied\s+\d+\s*(?:minute|hour|day|week|month)s? ago", re.I)
_EXTERNAL_URL = re.compile(r"naukri\.com/myapply/showAcp|naukri\.com/.*(?:redirect|companyRedirect)", re.I)
_EXTERNAL_TEXT = re.compile(r"redirected to (?:the )?company(?:'s)? (?:website|site)|continue (?:to|on) (?:the )?company(?:'s)? (?:website|site)|apply on (?:the )?company (?:website|site)", re.I)
_INDEED_REVIEW = re.compile(r"/form/review|review-module", re.I)
_INDEED_DONE = re.compile(r"post-apply|/applied|applystatus", re.I)


def evidence(signal: str, snap: dict[str, Any], text: str = "") -> dict[str, Any]:
    return {"signal": signal, "url": str(snap.get("url") or "")[:200], "at": time.time(),
            "text_hash": hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:12] if text else ""}


def _texts(snap: dict[str, Any]) -> tuple[str, str]:
    """(dialog / main text, top of the full page). A confirmation far down the page (another job's card, a footer) is not proof."""
    return str(snap.get("text") or ""), str(snap.get("full_text") or "")[:3000]


def _labels(snap: dict[str, Any]) -> list[str]:
    return [str(it.get("text") or it.get("label") or "").strip() for it in (snap.get("items") or []) if it.get("tag") != "a"]


def rejected(source: str, snap: dict[str, Any]) -> str:
    near, top = _texts(snap)
    m = REJECTED.search(near) or REJECTED.search(top)
    return m.group(0)[:120] if m else ""


def external(source: str, snap: dict[str, Any]) -> bool:
    url = str(snap.get("url") or "")
    if _EXTERNAL_URL.search(url):
        return True
    near, top = _texts(snap)
    return source in ("Naukri", "Indeed") and bool(_EXTERNAL_TEXT.search(near[:1500] or top[:1500]))


def confirmed(source: str, snap: dict[str, Any], attempt: dict[str, Any]) -> dict[str, Any] | None:
    """Proof that THIS attempt's application went through, or None. Needs: we pressed a submit-like control in this attempt (or the board's own
    one-click apply for Naukri), the page is not busy, not a refusal, not an external redirect, and the board's own success signal."""
    if snap.get("busy"):
        return None   # "100% Preparing review" / a spinner is not a result
    if rejected(source, snap) or external(source, snap):
        return None
    if not (attempt.get("submitted") or attempt.get("clicked_apply")):
        return None
    url = str(snap.get("url") or "")
    near, top = _texts(snap)
    if source == "Indeed":
        if _INDEED_DONE.search(url):
            return evidence("indeed post-apply page", snap, near[:300])
        if _INDEED_REVIEW.search(url):
            return None   # still the review step: a "submitted" word there is the step's own instruction text
    rx = _SENT.get(source)
    m = (rx.search(near) or rx.search(top)) if rx else None
    if m:
        return evidence(f"{source}: '{m.group(0)[:60]}'", snap, m.group(0))
    if source == "Wellfound" and attempt.get("submitted") and any(re.match(r"^undo\b", x, re.I) for x in _labels(snap)):
        return evidence("Wellfound: Undo shown after Send", snap)
    if attempt.get("submitted") and any(_APPLIED_BTN.match(x) for x in _labels(snap)):
        return evidence(f"{source}: the apply button now says Applied", snap)
    if source not in _SENT or source == "Form":
        m = _GENERIC.search(near) or _GENERIC.search(top)
        if m and attempt.get("submitted"):
            return evidence(f"page: '{m.group(0)[:60]}'", snap, m.group(0))
    return None


def prior_marker(snap: dict[str, Any], attempt: dict[str, Any], history: dict[str, Any] | None) -> dict[str, Any] | None:
    """'Applied 2d ago' / an Applied button shown BEFORE this attempt pressed anything. Not trusted when an earlier attempt of OURS on this
    job was refused or ended unverified: the board may show 'Applied' for an application it rejected as incomplete (Nov 24, Info Edge)."""
    if attempt.get("clicks") or attempt.get("submitted") or attempt.get("filled"):
        return None
    if history and (history.get("rejected") or history.get("unverified")):
        return None
    near, top = _texts(snap)
    if snap.get("already") or any(_APPLIED_BTN.match(x) for x in _labels(snap)):
        return evidence("board shows Applied before any click", snap)
    m = _PRIOR_TEXT.search(top) or _PRIOR_TEXT.search(near)
    if m:
        return evidence(f"board says '{m.group(0)[:50]}' before any click", snap, m.group(0))
    return None
