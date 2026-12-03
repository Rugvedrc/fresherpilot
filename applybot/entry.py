"""How to START an application when a portal offers several ways in (Nov 24 audit: "Apply manually" was chosen over "Autofill with resume").

A human picks the fastest way that keeps the data correct. Every entry-like button is put in ONE class, and the classes are ranked by that goal.
The order of the buttons on the page, or which one appeared last, never decides. Used by engine.do_job_detail (the rules) and plan.check_plan
(an AI plan that clicks a lower-ranked entry while a higher one is visible is corrected).

    classify(text) -> class name or ""        rank(text) -> 0 (best) .. 99 (not an entry button)
"""
from __future__ import annotations

import re

# best first
CLASSES: list[tuple[str, re.Pattern[str]]] = [
    ("resume_autofill", re.compile(r"(auto-?fill|autofill|auto fill|pre-?fill|parse|import|quick apply).{0,30}(resume|cv|r[ée]sum[ée])|(apply|start) with (my |your )?(resume|cv)|"
                                   r"upload (your |my )?(resume|cv)( to (apply|start|autofill))?$|use (my |your )?(resume|cv)\b|apply with resume", re.I)),
    ("reuse_last_application", re.compile(r"use (my |your )?(last|previous|existing) application|apply with (my )?(saved|existing) profile|continue (my )?(saved )?application", re.I)),
    ("guest", re.compile(r"(apply|continue) as (a )?guest|guest (apply|application)|apply without (an )?(account|signing in|registering)", re.I)),
    ("manual", re.compile(r"apply manually|manual(ly)? (apply|entry|application)|fill (in )?(the )?(form|application) manually|enter (my |your )?(details|information) manually", re.I)),
    ("apply", re.compile(r"^(apply|apply now|apply for this (job|position|role)|apply online|i'?m interested|start (my )?application|start applying|begin application|apply to (this )?job)\b", re.I)),
    ("social_apply", re.compile(r"(apply|sign in|continue|log ?in) with (linkedin|indeed|google|facebook|apple|seek|xing)|easy apply", re.I)),
    ("sign_in", re.compile(r"^(sign ?in|log ?in)\b", re.I)),
    ("create_account", re.compile(r"create (an )?account|register|sign ?up", re.I)),
    ("save_draft", re.compile(r"save (as )?(a )?draft|save for later|save and (exit|close)", re.I)),
]
RANK = {name: i for i, (name, _rx) in enumerate(CLASSES)}
NEVER = {"save_draft"}


def classify(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    for name, rx in CLASSES:
        if rx.search(t):
            return name
    return ""


def rank(text: str) -> int:
    c = classify(text)
    return RANK[c] if c and c not in NEVER else 99


def best(buttons: list[dict], text_key: str = "text") -> dict | None:
    """The entry button a human would press: the best-ranked class; ties keep page order. Disabled / never-classes are skipped."""
    cands = [b for b in buttons if not b.get("disabled") and rank(b.get(text_key, "")) < 99]
    if not cands:
        return None
    return min(cands, key=lambda b: rank(b.get(text_key, "")))
