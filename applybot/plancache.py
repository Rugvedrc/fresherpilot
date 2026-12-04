"""Remember what WORKED on a portal page, so the next job on the same portal needs no AI call and no re-thinking (owner idea, Nov 23: "I applied to NTT DATA,
cache it so that the next NTT DATA job needs no re-checking of fields").

How it works
  * A page has a SIGNATURE: host + page kind + the sorted (field kind, label) pairs + the moving buttons (Next / Save and Continue ...). Values, ids and the
    job's own text are NOT part of it, so the same step of the same portal gives the same signature for every job.
  * After the AI plan of a page led to the NEXT page without errors, the plan is stored per host: for every field set, either a reference into the
    candidate's profile ("profile:personal.first_name": follows later profile edits) or the literal answer ("No", "Yes", an option text), plus the button
    that moved on. Pages that needed a job-specific long text are never stored.
  * On a later page with the same signature the plan is BUILT FROM THE CACHE (current ids, current profile) when every empty required field is covered. It
    still goes through plan.check_plan and the same checks as an AI plan. If the page then shows errors or does not move, the entry is deleted and the AI
    takes over.
Files: <cache dir>/<host>.json, cache dir = $APPLYBOT_CACHE_DIR or <memory dir>/../site_cache. Entries older than 60 days are ignored."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

MAX_AGE_S = 60 * 24 * 3600
MOVE = re.compile(r"^(next|next step|continue|save and continue|save & continue|save and next|submit|submit application|review|review and submit|apply|apply now|send application|finish|add|add another|back)\b", re.I)
LONG_TEXT = 100   # a typed answer longer than this is job-specific (cover letter, "why us"): such pages are not cached


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()[:60]


def cache_dir() -> Path | None:
    env = os.environ.get("APPLYBOT_CACHE_DIR")
    if env:
        d = Path(env)
    else:
        try:
            from . import brain
            d = Path(brain.MEM_DIR).parent / "site_cache"
        except Exception:  # noqa: BLE001
            return None
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return d


def _path(host: str) -> Path | None:
    d = cache_dir()
    return d / (re.sub(r"[^a-z0-9.-]+", "_", host.lower()) + ".json") if d else None


def _load(host: str) -> dict:
    p = _path(host)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else {}
    except (OSError, ValueError):
        return {}


def _save(host: str, data: dict) -> None:
    p = _path(host)
    if not p:
        return
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def field_key(f: dict) -> str:
    """One field of a page: its block (a repeated section) + normalised label + kind. Same on every job of the portal."""
    return f"{_norm(f.get('block') or '')}|{_norm(f.get('label') or '')}|{f.get('kind')}"


# Companies on the same applicant-tracking system share their page layouts (Workday: same field names, same steps). A page learned on one
# Workday company is replayed on the next one (Dec 4: "once a form is known it should be fast"). Key = the ATS family instead of the host.
FAMILIES = (
    (r"myworkdayjobs\.com$|myworkdaysite\.com$|\.wd\d+\.", "ats:workday"),
    (r"\.fa\.[a-z0-9-]+\.oraclecloud\.com$|oraclecloud\.com$", "ats:oracle"),
    (r"successfactors\.(com|eu)$|sapsf\.", "ats:successfactors"),
    (r"taleo\.net$", "ats:taleo"),
    (r"greenhouse\.io$", "ats:greenhouse"),
    (r"lever\.co$", "ats:lever"),
    (r"ashbyhq\.com$", "ats:ashby"),
    (r"icims\.com$", "ats:icims"),
    (r"smartrecruiters\.com$", "ats:smartrecruiters"),
    (r"avature\.net$", "ats:avature"),
    (r"phenompeople\.com$", "ats:phenom"),
    (r"darwinbox\.(in|com)$", "ats:darwinbox"),
    (r"zohorecruit\.(com|in)$", "ats:zoho"),
)


def family(host: str) -> str:
    h = (host or "").lower()
    for rx, name in FAMILIES:
        if re.search(rx, h):
            return name
    return ""


def signature(snap: dict, kind: str, scope: str = "") -> str:
    fields = sorted({f"{f.get('kind')}:{_norm(f.get('label') or '')}:{_norm(f.get('block') or '')}" for f in snap.get("fields", []) if (f.get("label") or "").strip() or f.get("kind") == "file"})
    buttons = sorted({_norm(b["text"]) for b in snap.get("buttons", []) if MOVE.match((b.get("text") or "").strip())})
    raw = (scope or snap.get("host", "")) + "|" + kind + "|" + "|".join(fields) + "||" + "|".join(buttons)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _leaves(profile: dict) -> dict[str, str]:
    """normalised answer text -> profile path, for every short scalar of the profile (first path wins)."""
    out: dict[str, str] = {}

    def walk(x: Any, path: str) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("resume_text", "custom_answers"):
                    continue
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(x, list):
            for i, v in enumerate(x[:6]):
                walk(v, f"{path}[{i}]")
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):
            n = _norm(str(x))
            if len(n) >= 2 and len(str(x)) <= 80 and n not in out:
                out[n] = path
    walk(profile, "")
    return out


def _resolve(profile: dict, path: str) -> str | None:
    cur: Any = profile
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        try:
            cur = cur[int(part[1:-1])] if part.startswith("[") else cur[part]
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    return None if cur is None or isinstance(cur, (dict, list)) else str(cur)


def build_plan(snap: dict, kind: str, profile: dict) -> tuple[dict | None, str]:
    """(plan, signature). plan is None when there is no usable entry; the caller then asks the AI."""
    sig = signature(snap, kind)
    ent = _load(snap.get("host", "")).get(sig)
    fam = family(snap.get("host", ""))
    if (not ent or time.time() - float(ent.get("at", 0)) > MAX_AGE_S) and fam:   # never seen on this company: learned on another company of the same ATS?
        ent = _load(fam).get(signature(snap, kind, fam))
    if not ent or time.time() - float(ent.get("at", 0)) > MAX_AGE_S:
        return None, sig
    fields_by_key: dict[str, dict] = {}
    for f in snap["fields"]:
        fields_by_key.setdefault(field_key(f), f)
    acts: list[dict] = []
    covered: set[str] = set()
    for s in ent.get("sets", []):
        f = fields_by_key.get(s["key"])
        if not f:
            continue
        if s.get("ref"):
            val = _resolve(profile, s["ref"])
            if val is None:
                return None, sig   # the profile no longer has that fact: ask the AI
        else:
            val = s.get("value")
        if val is None:
            return None, sig
        acts.append({"do": s["do"], "id": f["id"], "value": val, "why": "cached"})
        covered.add(s["key"])
    for f in snap["fields"]:   # every empty REQUIRED field must be covered, else the AI must look at this page
        if f.get("required") and not f.get("value") and not f.get("checked") and f.get("kind") not in ("file",) and field_key(f) not in covered:
            return None, sig
    btn = next((b for b in snap["buttons"] if _norm(b["text"]) == ent.get("click") and not b["disabled"]), None)
    if not btn or not acts and not ent.get("click"):
        return None, sig
    acts.append({"do": "click", "id": btn["id"], "why": "cached"})
    return {"actions": acts, "note": f"replayed from the cache (worked {ent.get('n', 1)}x on this portal)"}, sig


def make_record(snap: dict, kind: str, executed: list[dict], clicked: str, profile: dict) -> dict | None:
    """What to remember after a plan: None when this page must not be cached (job-specific text, no click)."""
    if not clicked or not executed:
        return None
    leaves = _leaves(profile)
    fields = {f["id"]: f for f in snap["fields"]}
    sets = []
    for a in executed:
        if a.get("do") not in ("set", "tick", "upload"):
            continue
        f = fields.get(a.get("id"))
        if not f:
            continue
        if a["do"] == "upload":
            sets.append({"do": "upload", "key": field_key(f), "value": "resume"})
            continue
        val = str(a.get("value", ""))
        if a["do"] == "set" and (len(val) > LONG_TEXT or f.get("kind") == "textarea"):
            return None
        ref = leaves.get(_norm(val)) if a["do"] == "set" and f.get("kind") in ("text", "email", "tel", "number", "date", "combo", "select") else None
        sets.append({"do": a["do"], "key": field_key(f), "ref": ref, "value": None if ref else val})
    fam = family(snap.get("host", ""))
    return {"sig": signature(snap, kind), "host": snap.get("host", ""), "sets": sets, "click": _norm(clicked),
            "fam": fam, "fam_sig": signature(snap, kind, fam) if fam else ""}


def learn(rec: dict) -> None:
    for scope, sig in ((rec["host"], rec["sig"]), (rec.get("fam") or "", rec.get("fam_sig") or "")):
        if not scope or not sig:
            continue
        data = _load(scope)
        old = data.get(sig, {})
        data[sig] = {"sets": rec["sets"], "click": rec["click"], "n": int(old.get("n", 0)) + 1, "at": time.time()}
        for k in [k for k, v in data.items() if time.time() - float(v.get("at", 0)) > MAX_AGE_S]:
            data.pop(k, None)
        _save(scope, data)


def forget(host: str, sig: str, fam_sig: str = "") -> None:
    data = _load(host)
    if data.pop(sig, None) is not None:
        _save(host, data)
    fam = family(host)
    if fam and fam_sig:
        data = _load(fam)
        if data.pop(fam_sig, None) is not None:
            _save(fam, data)
