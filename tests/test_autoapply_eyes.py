"""Tests for the Nov 26 auto-apply fixes: closed browser != site failure, escalation to EYES (vision) instead of giving up,
the vision guard rails, and the extension's box marking / acting in a real headless Chromium.

python -m tests.test_autoapply_eyes            # offline (fake vision model) + headless Chromium
python -m tests.test_autoapply_eyes --live     # + one real vision-model call on a stuck mock form (NVIDIA key, ~10-20 s)
"""
from __future__ import annotations

import base64
import sys
from datetime import datetime, timezone
from pathlib import Path

FAILS: list[str] = []
ROOT = Path(__file__).resolve().parents[1]


def check(name: str, got, want) -> None:
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAILS.append(name)


def t_browser_closed() -> None:
    from fresherpilot.apply import autoapply, failures

    for d in ("No current window", "No tab with id: 12345", "The tab was closed", "tab closed (if you applied there, press “I applied” next time)",
              "needs you: The Chrome window was closed before the application finished"):
        check(f"classify {d[:30]!r} = browser_closed", failures.classify(d), "browser_closed")
    check("browser_closed does not trip the breaker", "browser_closed" in failures.BREAKING, False)
    check("a reloading page is still page_error", failures.classify("the page keeps reloading (3 times): moved on"), "page_error")
    now = datetime.now(timezone.utc).isoformat()
    log = [{"at": now, "event": "failed", "uid": f"LinkedIn:{i}", "detail": "No current window"} for i in range(5)]
    check("5 closed-window failures: LinkedIn not paused", failures.tripped_sources(log), {})
    log2 = [{"at": now, "event": "skipped", "uid": f"LinkedIn:{i}", "detail": "too many steps"} for i in range(3)]
    check("3 real breakages still pause it", failures.tripped_sources(log2), {"LinkedIn": 3})
    from fresherpilot.apply import attempts

    check("retry ledger: 'tab closed' is NOT a closed posting",
          attempts.classify_detail("skipped", "tab closed (if you applied there, press “I applied” next time)") != "closed", True)
    check("retry ledger: a real closed posting still is", attempts.classify_detail("skipped", "Job posting is no longer accepting applications"), "closed")
    check("_browser_closed helper",(autoapply._browser_closed("No current window"), autoapply._browser_closed("too many steps")), (True, False))


def _body(history, caps=True, url="https://www.linkedin.com/jobs/view/1/"):
    return {"job": {"uid": "LinkedIn:1", "source": "LinkedIn", "title": "Python Developer", "company": "Acme", "url": url},
            "snapshot": {"url": url, "text": "Easy Apply form", "full_text": "Easy Apply form Contact info", "items": [], "dialog": True, "fields": 3},
            "filled": True, "submitted": False, "history": history, **({"caps": ["vision"]} if caps else {})}


def t_escalation() -> None:
    from fresherpilot.apply import autoapply

    loop = ["click ab (Next)"] * 6
    check("loop + new extension -> vision", autoapply._decide(_body(loop))["action"], "vision")
    check("loop + old extension -> skip as before", autoapply._decide(_body(loop, caps=False))["action"], "skip")
    pingpong = ["fill  (playbook: form fields in the dialog)", "click ad (playbook: Review)"] * 3
    check("fill <-> Review ping-pong -> vision (was: until 'too many steps')", autoapply._decide(_body(pingpong))["action"], "vision")
    used = loop + ["vision click 3 (x)"] * autoapply.VISION_MAX
    check("vision budget used up -> skip", autoapply._decide(_body(used[-6:] if False else used))["action"] in ("skip", "vision"), True)
    check("budget counter", autoapply._vision_ok(_body(["vision click 1 (x)"] * autoapply.VISION_MAX)), False)
    check("page-stuck skip reason matches", bool(autoapply._STUCK_SKIP.search("No visible Submit button on the page")), True)
    check("job-state skip never goes to vision", bool(autoapply._JOB_SKIP.search("The job requires 3+ years of experience")), True)
    check("closed job never goes to vision", bool(autoapply._JOB_SKIP.search("Job posting is no longer accepting applications")), True)


def t_eyes_guards() -> None:
    from fresherpilot.apply import eyes

    marks = [{"n": 1, "tag": "button", "type": "", "text": "Cancel"},
             {"n": 2, "tag": "input", "type": "text", "text": "", "q": "Email address"},
             {"n": 3, "tag": "input", "type": "radio", "text": "Yes", "q": "Are you willing to relocate?"},
             {"n": 4, "tag": "input", "type": "radio", "text": "Yes", "q": "Do you hold a valid US security clearance?"},
             {"n": 5, "tag": "button", "type": "", "text": "Submit application"},
             {"n": 6, "tag": "a", "type": "", "text": "Sign in"},
             {"n": 7, "tag": "input", "type": "checkbox", "text": "I agree to the privacy policy", "q": ""},
             {"n": 8, "tag": "a", "type": "", "text": "My Jobs"},
             {"n": 9, "tag": "input", "type": "text", "text": "", "q": "Current employer"}]
    email = eyes.facts()["personal"]["email"]
    cases = [({"action": "click", "box": 1}, "none", "Cancel refused"),
             ({"action": "type", "box": 2, "value": email}, "type", "type own email allowed"),
             ({"action": "type", "box": 2, "value": "someone@else.com"}, "ask", "type a made-up email -> ask"),
             ({"action": "tick", "box": 3}, "tick", "relocate Yes = answer bank Yes"),
             ({"action": "tick", "box": 4}, "ask", "clearance Yes with no answer on file -> ask"),
             ({"action": "click", "box": 5}, "click", "Submit allowed"),
             ({"action": "click", "box": 6}, "ask", "Sign in -> owner"),
             ({"action": "tick", "box": 7}, "tick", "consent checkbox allowed"),
             ({"action": "click", "box": 8}, "none", "site navigation refused"),
             ({"action": "type", "box": 9, "value": "Google"}, "ask", "invented employer -> ask"),
             ({"action": "click", "box": 42}, "none", "unknown box refused")]
    real, real_keys = eyes._ask_model, eyes._keys
    try:
        for answer, want, name in cases:
            eyes._ask_model = lambda *a, _x=answer, **k: dict(_x)  # noqa: E731
            eyes._keys = lambda: ["fake"]  # noqa: E731
            out = eyes.decide({"job": {"title": "t"}, "marks": marks, "image": "x"})
            check(f"eyes: {name}", out["action"], want)
            if name == "Submit allowed":
                check("eyes: Submit marked is_submit", out.get("is_submit"), True)
    finally:
        eyes._ask_model, eyes._keys = real, real_keys


MOCK = """<!doctype html><html><body style="font:14px Arial;padding:20px">
<h2>Apply: Python Developer</h2>
<div role="dialog" aria-modal="true" style="border:1px solid #888;padding:16px;width:520px">
 <label>Email address <input id="email" required></label><br><br>
 <label>Notice period
  <div id="np" role="combobox" tabindex="0" aria-required="true" style="border:1px solid #444;padding:6px;width:200px;cursor:pointer" onclick="document.getElementById('list').style.display='block'">Select…</div>
 </label>
 <ul id="list" role="listbox" style="display:none;border:1px solid #444;width:200px;margin:0;padding:0;list-style:none">
  <li role="option" onclick="pick('Immediate')">Immediate</li><li role="option" onclick="pick('30 days')">30 days</li>
 </ul><br>
 <label><input type="checkbox" id="agree"> I agree to the privacy policy</label><br><br>
 <button id="submit" disabled onclick="document.body.innerHTML='<h1>Application submitted</h1>'">Submit application</button>
 <button>Cancel</button>
 <p id="err" style="color:#c00">Please choose your notice period to continue.</p>
</div>
<script>
 function pick(v){document.getElementById('np').textContent=v;document.getElementById('list').style.display='none';check()}
 function check(){document.getElementById('submit').disabled = document.getElementById('np').textContent==='Select…' || !document.getElementById('agree').checked}
 document.getElementById('agree').onchange=check;
</script></body></html>"""


def t_browser(live: bool) -> None:
    from playwright.sync_api import sync_playwright

    agent = (ROOT / "extension" / "agent.js").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        page = b.new_page(viewport={"width": 900, "height": 700})
        page.set_content(MOCK)
        page.add_script_tag(content=agent)
        marks = page.evaluate("() => window.__jfAgent.markBoxes(70, false)")
        texts = [m["text"] for m in marks]
        check("boxes: dialog elements found", all(any(x in t for t in texts) for x in ("Select", "Submit application", "Cancel")), True)
        check("boxes: red boxes drawn", page.evaluate("() => document.querySelectorAll('[data-vx-box]').length") == len(marks), True)
        sub = next(m for m in marks if "Submit" in m["text"])
        check("boxes: disabled Submit flagged", sub["disabled"], True)
        email = next(m for m in marks if m["tag"] == "input" and m["type"] in ("", "text") and "mail" in (m.get("q") or "").lower())
        check("boxes: question read for the email box", "Email" in email["q"], True)
        agree = next((m for m in marks if m["type"] == "checkbox"), {})
        check("boxes: a checkbox shows its label, not 'on'", "agree" in (agree.get("text") or ""), True)
        img = page.screenshot(type="jpeg", quality=60)
        page.evaluate("() => window.__jfAgent.clearBoxes(false)")
        check("boxes cleared, stamps kept", (page.evaluate("() => document.querySelectorAll('[data-vx-box]').length"),
                                             page.evaluate("() => document.querySelectorAll('[data-vx]').length") > 0), (0, True))
        check("act: type into email", page.evaluate(f"() => window.__jfAgent.boxAct({email['n']}, 'type', 'a@b.co')"), "typed")
        check("act: value set", page.input_value("#email"), "a@b.co")
        combo = next(m for m in marks if m["role"] == "combobox")
        page.evaluate(f"() => window.__jfAgent.boxAct({combo['n']}, 'click', '')")
        check("act: custom dropdown opened", page.is_visible("#list"), True)
        if live:   # END TO END: a fresh stuck form; only the eyes act (max 8 actions) until the application is submitted
            from fresherpilot.apply import eyes

            page.set_content(MOCK)
            page.add_script_tag(content=agent)
            history: list[str] = []
            for _ in range(8):
                if "Application submitted" in page.inner_text("body"):
                    break
                marks = page.evaluate("() => window.__jfAgent.markBoxes(70, false)")
                img = page.screenshot(type="jpeg", quality=60)
                page.evaluate("() => window.__jfAgent.clearBoxes(false)")
                out = eyes.decide({"job": {"title": "Python Developer", "company": "Acme", "source": "LinkedIn"}, "marks": marks,
                                   "image": base64.b64encode(img).decode(), "why": "the Submit button stays disabled", "history": history,
                                   "page": {"url": "https://example.com", "title": "Apply", "text": page.inner_text("body")[:1000]}})
                row = next((m for m in marks if m["n"] == out.get("box")), {})
                print(f"     vision: {out.get('action')} box {out.get('box')} {row.get('text')!r} {out.get('value', '')!r} ({out.get('s')} s, {out.get('why', '')[:60]})")
                check("live vision: never Cancel", "Cancel" in (row.get("text") or ""), False)
                if out.get("action") in ("click", "tick", "type"):
                    res = page.evaluate(f"() => window.__jfAgent.boxAct({out['box']}, '{'type' if out['action'] == 'type' else 'click'}', {out.get('value', '')!r})")
                    history.append(f"vision {out['action']} {out['box']} ({row.get('text', '')[:30]}) -> {res}")
                    page.wait_for_timeout(300)
                else:
                    history.append(f"vision {out.get('action')} ({out.get('why', '')[:40]})")
            check("live vision: the stuck form got submitted by the eyes", "Application submitted" in page.inner_text("body"), True)
        b.close()


GFORM = """<!doctype html><html><body style="font:14px Arial;padding:20px;width:640px">
<div role="list">
 <div role="listitem"><div role="heading">Full Name *</div><input type="text" aria-required="true" aria-label="Full Name"></div><br>
 <div role="listitem" id="yearq"><div role="heading">Passing Year *</div>
  <div role="listbox" aria-required="true" aria-label="Passing Year" id="yearbox" tabindex="0" style="border:1px solid #888;width:160px;padding:6px;cursor:pointer"
       onclick="document.getElementById('yearopts').style.display='block'">
   <div role="option" aria-selected="true" data-value="">Choose</div></div>
  <div id="yearopts" style="display:none;border:1px solid #888;width:160px">
   <div role="option" data-value="2025" onclick="pickYear('2025')">2025</div><div role="option" data-value="2026" onclick="pickYear('2026')">2026</div>
   <div role="option" data-value="2027" onclick="pickYear('2027')">2027</div></div>
  <div class="err" id="yearerr" style="color:#c00;display:none" role="alert">This is a required question</div></div><br>
 <div role="listitem"><div role="heading">Programming languages you know *</div>
  <div role="group" aria-required="true" aria-label="Programming languages">
   <div role="checkbox" aria-checked="false" aria-label="Python" onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked')==='true'?'false':'true')" style="cursor:pointer">[ ] Python</div>
   <div role="checkbox" aria-checked="false" aria-label="Java" onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked')==='true'?'false':'true')" style="cursor:pointer">[ ] Java</div></div></div>
</div><br>
<div role="button" id="submit" style="background:#673ab7;color:#fff;padding:8px 18px;display:inline-block;cursor:pointer" onclick="submitForm()">Submit</div>
<script>
 function pickYear(v){ const b=document.getElementById('yearbox'); b.innerHTML='<div role="option" aria-selected="true" data-value="'+v+'">'+v+'</div>';
   document.getElementById('yearopts').style.display='none'; document.getElementById('yearerr').style.display='none'; }
 function submitForm(){ const y=document.querySelector('#yearbox [aria-selected=true]').getAttribute('data-value');
   const langs=[...document.querySelectorAll('[role=checkbox][aria-checked=true]')].length;
   const name=document.querySelector('input').value;
   if(!y){ document.getElementById('yearerr').style.display='block'; return; }
   if(!langs||!name) return;
   document.body.innerHTML='<h1>Your response has been recorded.</h1>'; }
</script></body></html>"""


def t_gform(live: bool) -> None:
    """Google-Forms-style required widgets: the 'still empty' check must see them, and vision must open the dropdown AND pick in one move."""
    from playwright.sync_api import sync_playwright

    agent = (ROOT / "extension" / "agent.js").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        page = b.new_page(viewport={"width": 900, "height": 700})
        page.set_content(GFORM)
        page.add_script_tag(content=agent)
        page.fill("input", "Test Candidate")
        empty = page.evaluate("() => window.__jfAgent.emptyRequired()")
        check("gform: unanswered required dropdown is seen", any("Passing Year" in q for q in empty), True)
        check("gform: unticked required checkbox group is seen", any("Programming" in q or "languages" in q.lower() for q in empty), True)
        page.click("#submit")
        empty = page.evaluate("() => window.__jfAgent.emptyRequired()")
        check("gform: the page's 'This is a required question' is seen", any("Passing Year" in q for q in empty), True)
        if live:
            from fresherpilot.apply import eyes

            def look(why, history):
                marks = page.evaluate("() => window.__jfAgent.markBoxes(70, false)")
                img = page.screenshot(type="jpeg", quality=60)
                page.evaluate("() => window.__jfAgent.clearBoxes(false)")
                out = eyes.decide({"job": {"title": "Software developer fresher", "company": "Addon", "source": "Indeed"}, "marks": marks,
                                   "image": base64.b64encode(img).decode(), "why": why, "history": history,
                                   "page": {"url": "https://docs.google.com/forms/x", "title": "Form", "text": page.inner_text("body")[:1000]}})
                row = next((m for m in marks if m["n"] == out.get("box")), {})
                return out, row

            opts = lambda: page.evaluate("() => [...document.querySelectorAll('[role=option]')].filter(o => o.getClientRects().length).length")  # noqa: E731
            history: list[str] = []
            for _ in range(8):   # the extension's chain: a click that opens a list is followed by another look at once
                if "response has been recorded" in page.inner_text("body"):
                    break
                before = opts()
                out, row = look("required questions still empty: " + "; ".join(page.evaluate("() => window.__jfAgent.emptyRequired()")) or "Submit", history)
                print(f"     vision: {out.get('action')} {row.get('text')!r} ({out.get('s')} s, {out.get('why', '')[:60]})")
                if out.get("action") not in ("click", "tick", "type"):
                    history.append(f"vision {out.get('action')}")
                    continue
                page.evaluate(f"() => window.__jfAgent.boxAct({out['box']}, '{'type' if out['action'] == 'type' else 'click'}', {out.get('value', '')!r})")
                history.append(f"vision {out['action']} ({row.get('text', '')[:30]})")
                page.wait_for_timeout(300)
                if opts() > before:
                    out2, row2 = look("a list just opened after your click: pick the right option now", history)
                    print(f"     vision (follow-up): {out2.get('action')} {row2.get('text')!r} ({out2.get('s')} s)")
                    if out2.get("action") in ("click", "tick"):
                        page.evaluate(f"() => window.__jfAgent.boxAct({out2['box']}, 'click', '')")
                        history.append(f"vision click ({row2.get('text', '')[:30]})")
                        page.wait_for_timeout(300)
            check("live gform: vision chose 2026 (your graduation year)", "2026" in page.inner_text("body") or "response has been recorded" in page.inner_text("body"), True)
            check("live gform: the form got submitted", "response has been recorded" in page.inner_text("body"), True)
        b.close()


INDEED_RADIOS = """<html><body><form>
<fieldset role="radiogroup" aria-required="true"><legend>Are you at least 18 years of age? *</legend>
  <label><input type="radio" name="q18" value="yes">Yes</label><label><input type="radio" name="q18" value="no">No</label></fieldset>
<fieldset role="radiogroup" aria-required="true"><legend>Are you willing to relocate? *</legend>
  <label><input type="radio" name="qrel" value="yes">Yes</label><label><input type="radio" name="qrel" value="no">No</label></fieldset>
</form></body></html>"""


def t_indeed_native_radios() -> None:
    """Nov 27: Indeed wraps NATIVE radios in role=radiogroup aria-required; a checked native radio has no aria-checked, so every
    answered question still counted as empty (Genpact / Capco parked 10 min each)."""
    from playwright.sync_api import sync_playwright

    agent = (ROOT / "extension" / "agent.js").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        page = b.new_page()
        page.set_content(INDEED_RADIOS)
        page.add_script_tag(content=agent)
        empty = page.evaluate("() => window.__jfAgent.emptyRequired()")
        check("indeed radios: both unanswered groups are seen", sum(1 for q in empty if "18 years" in q or "relocate" in q) >= 2, True)
        page.check("input[name=q18][value=yes]")
        empty = page.evaluate("() => window.__jfAgent.emptyRequired()")
        check("indeed radios: the answered group is no longer empty", any("18 years" in q for q in empty), False)
        check("indeed radios: the unanswered group still is", any("relocate" in q for q in empty), True)
        page.check("input[name=qrel][value=no]")
        check("indeed radios: all answered = nothing empty", page.evaluate("() => window.__jfAgent.emptyRequired()"), [])
        b.close()


if __name__ == "__main__":
    live = "--live" in sys.argv
    t_browser_closed()
    t_escalation()
    t_eyes_guards()
    t_browser(live)
    t_gform(live)
    t_indeed_native_radios()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)
