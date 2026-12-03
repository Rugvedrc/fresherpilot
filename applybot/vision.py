"""LAYER 4: eyes (owner's design, Nov 24 2026: cache -> code -> text AI -> vision -> owner).

Used ONLY where the runner would otherwise give up on a page (stuck after several tries, no-progress watchdog). It draws a numbered red box on
every visible clickable / fillable element (set-of-marks; also open dropdown rows and icon-only buttons the page reader cannot name), takes a
JPEG of the viewport, and asks a vision model for ONE action on a box number. The engine then acts on that exact element (never a pixel
guess), checks the page changed, and goes back to the normal layers.

Models (measured Nov 24 on a marked form, the owner's NVIDIA keys, free): nemotron-3-nano-omni 1.2 s 2/3, nemotron-3.5-super-vl-120b 10 s 3/3.
Fast model first; after a step that changed nothing, the strong one. Set APPLYBOT_NO_VISION=1 to switch the layer off.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from typing import Any

import requests

FAST = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
STRONG = "nvidia/nemotron-3.5-super-vl-120b-a12b"
URL = "https://integrate.api.nvidia.com/v1/chat/completions"
MAX_ACTIONS = 6       # vision actions per job
MAX_SECONDS = 90      # vision time per job
MAX_BOXES = 60

MARK_JS = r"""(maxN) => {
  document.querySelectorAll('[data-vx-box]').forEach((e) => e.remove());
  document.querySelectorAll('[data-vx]').forEach((e) => e.removeAttribute('data-vx'));
  const sel = 'input:not([type=hidden]),select,textarea,button,a[href],[role=button],[role=option],[role=combobox],[role=checkbox],[role=radio],' +
              '[role=menuitem],[role=tab],[role=switch],[role=listbox] li,[contenteditable=true],[onclick],[tabindex]:not([tabindex="-1"])';
  const vw = innerWidth, vh = innerHeight, out = [];
  for (const el of document.querySelectorAll(sel)) {
    if (out.length >= maxN) break;
    if (el.closest('[data-vx]')) continue;          // a span inside an already-boxed button
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || +st.opacity === 0) continue;
    const cx = Math.min(vw - 1, Math.max(0, r.left + r.width / 2)), cy = Math.min(vh - 1, Math.max(0, r.top + r.height / 2));
    const top = document.elementFromPoint(cx, cy);
    const covered = !!top && !(el === top || el.contains(top) || top.contains(el));
    const n = out.length + 1;
    el.setAttribute('data-vx', String(n));
    const b = document.createElement('div');
    b.setAttribute('data-vx-box', '1');
    b.style.cssText = `position:fixed;left:${r.left - 2}px;top:${r.top - 2}px;width:${r.width + 4}px;height:${r.height + 4}px;` +
                      'border:2px solid #e00;pointer-events:none;z-index:2147483647;box-sizing:border-box';
    const t = document.createElement('span');
    t.textContent = String(n);
    t.style.cssText = 'position:absolute;right:0;top:0;background:#e00;color:#fff;font:bold 11px Arial;padding:0 3px;line-height:13px';
    b.appendChild(t);
    document.documentElement.appendChild(b);
    const type = (el.getAttribute('type') || '').toLowerCase();
    const text = (type === 'password' ? '' : (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') ||
                  el.getAttribute('placeholder') || '')).replace(/\s+/g, ' ').trim().slice(0, 50);
    out.push({ n, tag: el.tagName.toLowerCase(), type, role: el.getAttribute('role') || '', text, fp: el.getAttribute('data-fp') || '',
               covered, checked: !!el.checked });
  }
  return out;
}"""
CLEAR_JS = "() => document.querySelectorAll('[data-vx-box]').forEach((e) => e.remove())"

# Portal chrome, never part of an application (Nov 24 Stryker: after Submit, vision opened the language menu 'English', then 'Active (1)' and
# 'Related Actions' in the candidate home).
NAV = re.compile(r"^(english|language|deutsch|fran[cç]ais|espa[nñ]ol|settings|help|menu|search|search for jobs|view all jobs|candidate home|home|my applications|"
                 r"my profile|profile|account|active( \(\d+\))?|inactive( \(\d+\))?|related actions|job alerts|saved jobs|notifications|careers home)\b", re.I)

SYSTEM = (
    "You look at a screenshot of a job application page. Red numbered boxes mark every clickable or fillable element; a list of the boxes "
    "(number, element, text) comes with it. An automatic form filler is STUCK on this page and you give it ONE next action.\n"
    "Goal: move this application forward truthfully, using ONLY the candidate facts given. Rules:\n"
    "- Never click Cancel, Back, Delete, Withdraw, Discard, sign out, or a social login (Google, LinkedIn, Facebook, Apple).\n"
    "- Never invent a fact. If a required answer is not in the facts, or the page shows a CAPTCHA / 'verify you are human', answer action 'ask'.\n"
    "- A closed dropdown: click its box. An open list: click the box of the right row. A field: 'type' with the value.\n"
    "- If something covers the form (cookie banner, popup), deal with it first (prefer 'reject non-essential' / close).\n"
    "- Never click language, settings, account, profile, search, menus, 'Candidate Home', 'My Applications' or other navigation: only the "
    "application form itself and its Next / Save / Continue / Submit buttons.\n"
    "- 'question' = what the field or page asks, read from the SCREEN (labels may be drawn as images or icons).\n"
    'Answer ONLY JSON: {"action": "click|type|tick|ask|none", "box": <number or 0>, "value": "<text for type>", '
    '"question": "<what it asks>", "why": "<few words>"}'
)


def keys() -> list[str]:
    return [k for k in (os.getenv("NVIDIA_API_KEY"), os.getenv("NVIDIA_API_KEY1"), os.getenv("NVIDIA_API_KEY2")) if k]


def available() -> bool:
    return os.environ.get("APPLYBOT_NO_VISION") != "1" and bool(keys())


def look(page, focus=None, max_boxes: int = MAX_BOXES) -> tuple[str, list[dict]]:
    """Scroll the problem into view, box every element, JPEG of the viewport (base64). The data-vx stamps stay until the next look."""
    if focus is not None:
        try:
            focus.scroll_into_view_if_needed(timeout=2500)
        except Exception:  # noqa: BLE001
            pass
    marks = page.evaluate(MARK_JS, max_boxes) or []
    try:
        img = page.screenshot(type="jpeg", quality=55, timeout=6000)
    finally:
        try:
            page.evaluate(CLEAR_JS)
        except Exception:  # noqa: BLE001
            pass
    return base64.b64encode(img).decode(), marks


def legend(marks: list[dict]) -> str:
    rows = []
    for m in marks:
        what = m["role"] or (m["tag"] + (f"[{m['type']}]" if m["type"] else ""))
        extra = (" (checked)" if m.get("checked") else "") + (" (covered by something)" if m.get("covered") else "")
        rows.append(f"{m['n']}: {what} {m['text']!r}{extra}")
    return "\n".join(rows)


def ask(img_b64: str, context: str, strong: bool = False, timeout: int = 45) -> dict | None:
    """One action from the vision model, or None (no key, refused, unreadable)."""
    model = STRONG if strong else FAST
    for i, key in enumerate(keys()):
        try:
            r = requests.post(URL, headers={"Authorization": f"Bearer {key}"}, timeout=timeout, json={
                "model": model, "temperature": 0, "max_tokens": 700,
                "chat_template_kwargs": {"thinking": False, "enable_thinking": False},
                "messages": [{"role": "system", "content": SYSTEM},
                             {"role": "user", "content": [{"type": "text", "text": context},
                                                          {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + img_b64}}]}]})
        except requests.RequestException:
            continue
        if r.status_code in (401, 403, 404, 429) or r.status_code >= 500:
            continue   # this key is out / busy: the next one
        try:
            msg = r.json()["choices"][0]["message"]
            text = (msg.get("content") or "") or (msg.get("reasoning_content") or "")
            m = re.search(r"\{.*\}", text, re.S)
            out = json.loads(m.group(0)) if m else None
        except Exception:  # noqa: BLE001
            out = None
        if isinstance(out, dict):
            out["_model"] = model
            return out
    return None


def context(job: dict, facts: str, why: str, history: list[dict], marks: list[dict]) -> str:
    hist = "\n".join(f"- {h.get('action', '')[:70]} -> {h.get('result', '')[:70]}" for h in history[-6:])
    return (f"Job: {job.get('title', '')[:80]} at {job.get('company', '')[:50]}\n"
            f"Why the filler is stuck: {why[:300]}\n"
            f"Recent steps:\n{hist or '- none'}\n"
            f"Candidate facts (the only true values): {facts[:3500]}\n"
            f"Boxes:\n{legend(marks)}")


def budget_left(state: dict) -> bool:
    if state.get("t0") is None:
        state["t0"] = time.time()
    return state.get("n", 0) < MAX_ACTIONS and time.time() - state["t0"] < MAX_SECONDS
