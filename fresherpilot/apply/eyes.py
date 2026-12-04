"""EYES for the browser extension (Nov 26 2026): what a human (or Claude in Chrome) does when a form "doesn't work":
LOOK at the page. Used only when the cheap path is stuck (same step repeated, no safe button, required fields the filler
couldn't operate, chosen button gone). The extension draws numbered boxes on every element, screenshots the tab, and this
module asks a vision model for ONE action on a box. The extension acts, re-reads the page, and the normal agent continues.

Model: NVIDIA nemotron-3.5-super-vl-120b (strong, ~10 s, 3/3 on marked forms) first, nemotron-3-nano-omni (fast) as fallback.
Guard rails (code, after the model): never Cancel / Back / Withdraw / Discard / delete / logins / site navigation; typed values
must be one of the candidate's facts (me.json), else the question goes to the owner; sign-in walls and CAPTCHAs go to the owner.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

import requests

STRONG = "nvidia/nemotron-3.5-super-vl-120b-a12b"
FAST = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
URL = "https://integrate.api.nvidia.com/v1/chat/completions"

NEVER = re.compile(r"^\s*(cancel|back|previous|delete|remove|withdraw|discard|exit|close application|sign ?out|log ?out|reset|clear( all)?)\b|"
                   r"continue with (google|linkedin|facebook|apple|microsoft)|sign (in|up) with|unsubscribe|report (this )?job|save (for later|job)|"
                   r"(view|watch|see) (a |an )?(short )?(ad|advert|video ad)|site-?wide access|unlock (the )?(content|access|page|link)|rewarded ad|ad to (continue|unlock)|skip ad|explore (all )?jobs|browse (all )?jobs|privacy|terms (of|and) (use|service|conditions)|terms ?& ?conditions|cookie|legal notice|\bpolic(y|ies)\b|accommodat|accessibility|equal (employment )?opportunit|\beeo\b|know (more|about)|learn more|read more|\bhelp\b|\bfaq|about us|disclaimer|data protection|gdpr|candidate (data|privacy)|fraud|scam|recruitment fraud|contact us|careers? home|our (culture|values|benefits)|life at ", re.I)   # Dec 4: never ads / never wander off a dead job page
NAV = re.compile(r"^(english|language|settings|help|menu|search|search for jobs|view all jobs|home|my applications|my jobs|my profile|profile|account|"
                 r"notifications|messaging|jobs|network|careers home|similar jobs|people also viewed|show more jobs)\b", re.I)
LOGIN = re.compile(r"^\s*(sign ?in|log ?in|create (an )?account|register|join now)\b", re.I)
CONSENT = re.compile(r"agree|consent|terms|privacy|acknowledge|certify|confirm|declare|accept", re.I)
SUBMIT = re.compile(r"submit|send application|finish|apply now|^apply$", re.I)

SYSTEM = (
    "You look at a screenshot of a job application in the candidate's browser. Red numbered boxes mark every clickable or fillable "
    "element; a list of the boxes comes with it (number, element, text, the question it belongs to, its current value). An automatic "
    "agent is STUCK here; you give ONE next action that moves THIS application forward, like a careful human would.\n"
    "Rules:\n- Use ONLY the candidate facts given; never invent an answer. If a required answer is not in the facts, action 'ask' with the question.\n"
    "- A CAPTCHA / 'verify you are human' / a sign-in or account wall: action 'ask'.\n"
    "- Look for what blocks progress: a red error message, an unanswered required question, a closed dropdown, an unticked consent box, "
    "a popup/cookie banner covering the form, a disabled button (find what it needs), a Next/Review/Submit button further down.\n"
    "- A closed dropdown: click its box; an open list: click the right row; a text box: 'type' with the value; a checkbox/radio: 'tick'.\n"
    "- Never click Cancel, Back, Delete, Withdraw, Discard, Save for later, logins, or site navigation (Home, Jobs, Profile, Search...).\n"
    "- If the page clearly says the application was SENT/SUBMITTED, action 'done'. If the job is closed / you are ineligible, action 'skip'.\n"
    "- A text box with the error 'Invalid input' (LinkedIn) accepts ONLY A NUMBER: never retype the same words; type the number from the facts "
    "(notice period immediate = 0, experience in years as a decimal, e.g. 0.7).\n"
    'Answer ONLY JSON: {"action": "click|type|tick|ask|done|skip|none", "box": <number or 0>, "value": "<text for type>", '
    '"question": "<the question, for ask/type>", "why": "<few words>"}'
)


def _keys() -> list[str]:
    from fresherpilot.core import users
    from fresherpilot.jobs import llm_filter

    return list(dict.fromkeys(llm_filter._split_keys(users.key("NVIDIA_API_KEY"))))


def facts() -> dict[str, Any]:
    """The candidate facts the model may use (me.json, without the resume-only parts)."""
    from fresherpilot.apply import applicant

    p = applicant.load_profile()
    out = {k: p.get(k) for k in ("personal", "links", "job_preferences", "custom_answers", "diversity")}
    out["education"] = [{k: e.get(k) for k in ("degree", "field", "institution", "start_year", "end_year", "cgpa", "percentage")} for e in p.get("education") or []]
    out["experience"] = [{k: e.get(k) for k in ("employer", "title", "start", "end", "current")} for e in p.get("experience") or []]
    sk = p.get("skills") or {}
    out["skills"] = [i for r in (sk.get("rows") or []) for i in r.get("items", [])] + list(sk.get("form_only") or []) if isinstance(sk, dict) else sk
    return out


def _leaves(x: Any) -> list[str]:
    if isinstance(x, dict):
        return [v for y in x.values() for v in _leaves(y)]
    if isinstance(x, list):
        return [v for y in x for v in _leaves(y)]
    return [str(x)] if x not in (None, "") else []


def _n(s: str) -> str:
    return re.sub(r"[^a-z0-9@.+]", "", str(s or "").lower())


def value_ok(value: str, f: dict[str, Any]) -> bool:
    """The typed value is one of the candidate's facts (exact, or a whole part of a longer fact such as a first name)."""
    v = _n(value)
    if not v:
        return False
    leaves = [_n(x) for x in _leaves(f)]
    if v in leaves:
        return True
    if len(v) >= 3:
        words = {_n(w) for x in _leaves(f) for w in re.split(r"[\s,;/()|-]+", str(x))}
        return v in words or (len(v) >= 6 and any(v in x for x in leaves))
    return False


def bank(question: str) -> str:
    """The answer bank's answer to a standard question ("" = none on file / not a standard question)."""
    from fresherpilot.apply import answerbank, applicant

    try:
        r = answerbank.bank_answer({"label": question or "", "type": "radio"}, applicant.load_profile())
    except Exception:  # noqa: BLE001
        return ""
    return str(r[0]) if r and r[0] else ""


def _ask_model(model: str, key: str, context: str, image: str, timeout: int) -> dict | None:
    r = requests.post(URL, headers={"Authorization": f"Bearer {key}"}, timeout=timeout, json={
        "model": model, "temperature": 0, "max_tokens": 700,
        "chat_template_kwargs": {"thinking": False, "enable_thinking": False},
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": [{"type": "text", "text": context},
                                                  {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}}]}]})
    if r.status_code != 200:
        return None
    msg = r.json()["choices"][0]["message"]
    text = (msg.get("content") or "") or (msg.get("reasoning_content") or "")
    m = re.search(r"\{.*\}", text, re.S)
    try:
        out = json.loads(m.group(0)) if m else None
    except ValueError:
        out = None
    return out if isinstance(out, dict) else None


def decide(body: dict[str, Any]) -> dict[str, Any]:
    """One checked action for the extension: {action, box, value, why, question, is_submit, model}."""
    job, marks, image = body.get("job") or {}, body.get("marks") or [], body.get("image") or ""
    if not image or not marks:
        return {"action": "none", "why": "no screenshot / no elements"}
    f = facts()
    legend = "\n".join(
        f"{m['n']}: {m.get('role') or m.get('tag')}{'[' + m['type'] + ']' if m.get('type') else ''} {m.get('text')!r}"
        + (f" q={m['q']!r}" if m.get("q") and m.get("q") != m.get("text") else "")
        + (f" value={m['value']!r}" if m.get("value") else "") + (" (checked)" if m.get("checked") else "")
        + (" (disabled)" if m.get("disabled") else "") + (" (covered)" if m.get("covered") else "") + (" (in dialog)" if m.get("in_dialog") else "")
        for m in marks)
    page = body.get("page") or {}
    hist = "\n".join(f"- {h}"[:140] for h in (body.get("history") or [])[-8:])
    context = (f"Job: {job.get('title', '')} at {job.get('company', '')} ({job.get('source', '')})\nPage: {page.get('title', '')} {page.get('url', '')[:120]}\n"
               f"Why the agent is stuck: {str(body.get('why') or '')[:300]}\nRecent steps:\n{hist or '- none'}\n"
               f"Candidate facts (the only true values): {json.dumps(f, ensure_ascii=False)[:3500]}\n"
               f"Page text (start): {str(page.get('text') or '')[:1200]}\nBoxes:\n{legend}")
    t0, out, model = time.time(), None, ""
    for mdl, timeout in ((STRONG, 50), (FAST, 30)):
        for key in _keys():
            try:
                out = _ask_model(mdl, key, context, image, timeout)
            except requests.RequestException:
                out = None
            if out:
                model = mdl
                break
        if out:
            break
    if not out:
        return {"action": "none", "why": "vision model unavailable"}
    act = str(out.get("action") or "none").lower()
    if re.search(r"captcha|recaptcha|not a robot|verify you are (a )?human|security check", f"{out.get('why', '')} {out.get('question', '')}", re.I):
        # a bot check is the owner's step (Nov 26: vision answered "box 0" on Indeed's reCAPTCHA and the job ended as a plain skip)
        return {"action": "ask", "box": 0, "value": "", "question": "Solve the security check (CAPTCHA) in the tab", "why": "bot check", "model": model.split("/")[-1]}
    box = int(out.get("box") or 0) if str(out.get("box") or "0").isdigit() else 0
    mark = next((m for m in marks if m.get("n") == box), None)
    res = {"action": act, "box": box, "value": str(out.get("value") or "")[:200], "question": str(out.get("question") or "")[:200],
           "why": str(out.get("why") or "")[:120], "model": model.split("/")[-1], "s": round(time.time() - t0, 1)}
    if act in ("click", "type", "tick"):
        if not mark:
            return {**res, "action": "none", "why": f"box {box} does not exist"}
        label = f"{mark.get('text') or ''}".strip()
        if NEVER.search(label) or NAV.match(label):
            return {**res, "action": "none", "why": f"refused: '{label[:40]}' leaves or derails the application"}
        if LOGIN.match(label):
            return {**res, "action": "ask", "question": "This site wants you to sign in / create an account"}
        if act == "type":
            if mark.get("type") == "password":
                return {**res, "action": "ask", "question": "a password is needed"}
            q = res["question"] or mark.get("q") or ""
            if not value_ok(res["value"], f) and _n(bank(q)) != _n(res["value"]):
                return {**res, "action": "ask", "question": res["question"] or mark.get("q") or label or "a required question",
                        "why": f"'{res['value'][:40]}' is not one of your facts"}
        if act == "tick" or (act == "click" and mark.get("type") in ("radio", "checkbox") or mark.get("role") in ("radio", "checkbox")):
            q = mark.get("q") or res["question"] or ""
            yn = re.fullmatch(r"\s*(yes|no)\s*", label, re.I)
            if yn:   # a Yes / No answer must be the answer bank's answer to that question
                from applybot.choose import match_option

                ans = bank(q)
                if not ans or not match_option(ans, [label]):
                    return {**res, "action": "ask", "question": q or label, "why": f"no answer on file for this yes/no question ({ans or 'none'})"}
            elif not (CONSENT.search(f"{label} {q}") or value_ok(label, f) or (q and _n(bank(q)) == _n(label))):
                return {**res, "action": "ask", "question": q or label, "why": "not sure this tick is true for you"}
        res["is_submit"] = bool(SUBMIT.search(label))
    return res
