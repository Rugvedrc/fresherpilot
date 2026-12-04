"""Offline acceptance tests for the Nov 24 2026 root-cause fixes (no browser, no AI, no network).

python -m tests.test_production_rules

1. one strict option matcher: every near miss from the audit is refused, real matches still found
2. answer bank: questions about someone else never get the candidate's own details
3. verifier: "applied" only with the board's own proof; refusals / redirects / busy pages / title-only pages are never applied
4. the decide() gate: an AI or playbook "done" without proof becomes wait -> unverified
5. entry choice: Autofill with resume beats Apply manually in any order
6. plan check: unreadable questions are not filled; entry k of a repeated block gets profile entry k
"""
from __future__ import annotations

import sys

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAILS.append(name)


def t_matcher() -> None:
    from applybot.choose import match_option as m

    refused = [("Yes", ["Pune", "Hyderabad"]), ("Karnataka", ["Kerala", "Goa", "Tamil Nadu"]),
               ("Bachelor of Engineering", ["Bachelor of Arts", "Master of Engineering", "Diploma"]), ("Male", ["Female", "Prefer not to say"]),
               ("No", ["Not Applicable", "Yes"]), ("Job portal", ["LinkedIn", "Naukri", "Employee Referral"]), ("India", ["Indiana", "Indonesia"]),
               ("IT", ["Digital Marketing", "Finance"]), ("India", ["British Indian Ocean Territory", "Indonesia"]),
               ("Yes", ["Yes - immediately", "Yes - in 30 days"])]
    for v, opts in refused:
        check(f"refuse {v!r} among {opts[:2]}", m(v, opts), "")
    found = [("India", ["Afghanistan", "India", "Iran"], "India"), ("India", ["India (+91)", "Indonesia (+62)"], "India (+91)"),
             ("B.E.", ["Bachelor of Engineering", "Master of Engineering"], "Bachelor of Engineering"),
             ("Bachelor of Engineering", ["Bachelor of Engineering (B.E.)", "Master of Engineering"], "Bachelor of Engineering (B.E.)"),
             ("0", ["0-1 years", "1-3 years"], "0-1 years"), ("Yes", ["Yes", "No"], "Yes"), ("No", ["Yes", "No"], "No"),
             ("Karnataka", ["KA", "MH"], "KA"), ("Bengaluru", ["Bangalore", "Mumbai"], "Bangalore")]
    for v, opts, want in found:
        check(f"find {v!r} -> {want!r}", m(v, opts), want)
    from fresherpilot.apply.applicant import match_option as m2

    check("extension answers use the same matcher", m2("Male", ["Female", "Prefer not to say"]), "")


def t_bank() -> None:
    from fresherpilot.apply import answerbank as a

    prof = {"personal": {"phone": "9999999999", "email": "me@x.com", "first_name": "R", "full_name": "R K"}, "links": {}, "job_preferences": {}}
    for label in ("Reference's phone number", "Father's name", "Emergency contact email", "Manager's name", "Referee mobile"):
        check(f"bank: {label!r} not the candidate's", a.bank_answer({"label": label, "type": "text"}, prof), ("", True))
    check("bank: own phone still answered", a.bank_answer({"label": "Mobile number", "type": "text"}, prof)[0], "9999999999")
    p2 = {"experience": [{"employer": "Acme"}, {"employer": "Beta"}], "personal": {}, "job_preferences": {}}
    check("bank: work entry 2 = experience[1]", a.bank_answer({"label": "Employer", "type": "text", "entry": 1}, p2)[0], "Beta")
    check("bank: work entry 3 (none in profile) = empty", a.bank_answer({"label": "Employer", "type": "text", "entry": 2}, p2)[0], "")


def t_verify() -> None:
    from fresherpilot.apply import verify as v

    att = {"submitted": True, "clicks": 3, "clicked_apply": True, "filled": True}
    naukri_ok = {"url": "https://www.naukri.com/myapply/saveApply?x=1", "title": "Apply Confirmation", "text": 'Applied to "AI Engineer"', "full_text": "", "items": []}
    check("Naukri 'Applied to \"title\"' = confirmed", bool(v.confirmed("Naukri", naukri_ok, att)), True)
    naukri_title_only = {"url": "https://www.naukri.com/myapply/saveApply?x=1", "title": "Apply Confirmation", "text": "", "full_text": "", "items": []}
    check("Naukri page TITLE alone is not proof", v.confirmed("Naukri", naukri_title_only, att), None)
    rej = {"url": "https://www.naukri.com/myapply/saveApply", "title": "Apply Confirmation",
           "text": "Your application was not accepted due to incomplete information", "full_text": "", "items": [{"text": "Applied", "tag": "button"}]}
    check("Naukri refusal = rejected", bool(v.rejected("Naukri", rej)), True)
    check("Naukri refusal is never confirmed (even with an Applied button)", v.confirmed("Naukri", rej, att), None)
    acp = {"url": "https://www.naukri.com/myapply/showAcp?file=1", "text": "", "full_text": "", "items": []}
    check("Naukri showAcp = external redirect", v.external("Naukri", acp), True)
    check("Naukri showAcp never confirmed", v.confirmed("Naukri", acp, att), None)
    prep = {"url": "https://smartapply.indeed.com/beta/indeedapply/form/review-module", "text": "100% Preparing review", "busy": "loading text",
            "full_text": "", "items": []}
    check("Indeed 'Preparing review' (busy) never confirmed", v.confirmed("Indeed", prep, att), None)
    review = {"url": "https://smartapply.indeed.com/beta/indeedapply/form/review-module", "text": "Please review your application. Application submitted when you press Submit",
              "full_text": "", "items": []}
    check("Indeed review step text is not proof", v.confirmed("Indeed", review, att), None)
    post = {"url": "https://smartapply.indeed.com/beta/indeedapply/form/post-apply", "text": "Your application has been submitted!", "full_text": "", "items": []}
    check("Indeed post-apply = confirmed", bool(v.confirmed("Indeed", post, att)), True)
    li = {"url": "https://www.linkedin.com/jobs/view/1", "text": "Your application was sent to Acme", "full_text": "", "items": []}
    check("LinkedIn 'application was sent' = confirmed", bool(v.confirmed("LinkedIn", li, att)), True)
    check("nothing pressed = never confirmed", v.confirmed("LinkedIn", li, {"submitted": False, "clicks": 0, "clicked_apply": False}), None)
    wf = {"url": "https://wellfound.com/jobs/1", "text": "", "full_text": "", "items": []}
    check("Wellfound 'form gone' is not proof", v.confirmed("Wellfound", wf, att), None)
    marker = {"url": "https://www.linkedin.com/jobs/view/1", "text": "", "full_text": "Applied 2 days ago", "items": [], "already": True}
    fresh = {"submitted": False, "clicks": 0, "filled": False}
    check("Applied marker before any click = applied earlier", bool(v.prior_marker(marker, fresh, {})), True)
    check("Applied marker after OUR refused attempt is not trusted", v.prior_marker(marker, fresh, {"rejected": 1}), None)
    check("Applied marker mid-flow (after a click) is not trusted", v.prior_marker(marker, {"clicks": 2}, {}), None)


def t_gate() -> None:
    from fresherpilot.apply import attempts, autoapply

    real_get = attempts.get
    attempts.get = lambda uid: {}   # no ledger file needed
    try:
        snap = {"url": "https://www.naukri.com/myapply/saveApply", "title": "Apply Confirmation", "text": "", "full_text": "", "items": []}
        body = {"job": {"uid": "Naukri:t1", "source": "Naukri"}, "snapshot": snap, "submitted": True, "history": ["click ab (Naukri Save)"]}
        out = autoapply._gate(body, {"action": "done", "key": "", "reason": "The page title indicates Apply Confirmation"})
        check("gate: AI done on a title-only page -> wait", out["action"], "wait")
        body["history"] += ["wait  (proof wait: x)"] * 3
        out = autoapply._gate(body, {"action": "done", "key": "", "reason": "x"})
        check("gate: still no proof -> unverified skip", (out["action"], out.get("code")), ("skip", "unverified"))
        snap2 = dict(snap, text='Applied to "AI Engineer"')
        out = autoapply._gate({**body, "snapshot": snap2}, {"action": "done", "key": "", "reason": "x"})
        check("gate: board proof -> done with evidence", (out["action"], bool(out.get("evidence"))), ("done", True))
        check("report() accepts it (proof stored)", "Naukri:t1" in autoapply.STATE.get("verified", {}), True)
        autoapply.STATE.get("verified", {}).pop("Naukri:t1", None)
    finally:
        attempts.get = real_get


def t_entry_and_plan() -> None:
    from applybot import entry, plan

    for order in (["Apply Manually", "Autofill with Resume", "Use My Last Application"], ["Autofill with Resume", "Apply Manually"],
                  ["Use My Last Application", "Apply Manually", "Upload your resume"]):
        b = entry.best([{"text": t} for t in order])
        check(f"entry: best of {order}", entry.classify(b["text"]), "resume_autofill")
    check("entry: save as draft never chosen", entry.best([{"text": "Save as draft"}]), None)
    prof = {"education": [{"institution": "GEC"}, {"institution": "XYZ Junior College"}], "experience": [{"employer": "Acme"}]}
    snap = {"fields": [
        {"id": "f1", "kind": "text", "label": "School", "section": "Education", "entry": 1, "required": True, "value": "", "q_conf": "high"},
        {"id": "f2", "kind": "text", "label": "", "required": True, "value": "", "q_conf": "none"}],
        "buttons": [{"id": "b1", "text": "Apply Manually"}, {"id": "b2", "text": "Autofill with Resume"}]}
    acts = plan.check_plan({"actions": [{"do": "set", "id": "f1", "value": "GEC"}, {"do": "set", "id": "f2", "value": "x"},
                                        {"do": "click", "id": "b1"}]}, snap, lambda l: True, [], profile=prof)
    check("plan: education entry 2 gets education[1]", acts[0]["value"], "XYZ Junior College")
    check("plan: unreadable question not filled", acts[1]["do"], "_dropped")
    # Dec 5: the AI's click is never rewritten into "a better way in" (Dec 4 Micron: the rewrite chose a match-score widget); the ranking is advice in the prompt
    check("plan: the AI's entry click is kept (no rewrite)", acts[2]["id"], "b1")


def t_unknown_tech() -> None:
    """Experience questions about tools NOT in the owner's file get the honest No / 0; any tool he has goes to the AI (Nov 26)."""
    from fresherpilot.apply import applicant as a

    p = a.load_profile()
    cases = [("Experience in Selenium and Java ??", "text", [], "No"), ("Years of experience in Java", "text", [], "0"),
             ("Hands-on experience with Kubernetes", "text", ["Yes", "No"], "No"), ("Do you have experience in Python?", "text", [], None),
             ("Experience with LangChain", "text", [], None), ("Experience in this role?", "text", [], None), ("Experience in Selenium, Python", "text", [], None)]
    # used but kept off the resume (me.json skills.form_only, Dec 3): never an automatic No / 0
    for tool in ("React", "React.js", "ReactJS", "React JS", "TypeScript", "JavaScript", "JS", "HTML5", "CSS3", "Tailwind", "Bootstrap", "Frontend", "Front-end Development", "HTML, CSS and JavaScript"):
        cases += [(f"Do you have experience in {tool}?", "radio", ["Yes", "No"], None), (f"Years of experience in {tool}", "number", [], None)]
    cases.append(("Hands-on experience with Angular", "text", ["Yes", "No"], "No"))
    from applybot import answers as ab, plan as pl, engine as en
    for s, w in (("React", True), ("ReactJS", True), ("HTML/CSS", True), ("CSS", True), ("SQL", True), ("JavaScript", True), ("React Native", False), ("Java", False), ("Angular", False)):
        check(f"runner may tick {s!r}", ab.known_skill(p, s), w)
    run = en.Run.__new__(en.Run)
    run.profile = {**p, "resume_text": "Python"}
    check("runner _supported uses it", (run._supported("TypeScript"), run._supported("Kubernetes")), (True, False))
    check("runner facts / app facts name them", ("React.js" in pl.facts_text(p), "React.js" in ab.compact_profile(p), "also uses (not on the resume)" in a.compact_profile(p)), (True, True, True))
    check("JD keywords: React is not 'not in the resume'", "react" in a._jd_keywords("We need React, TypeScript and Kubernetes")[1], False)
    for lab, typ, opts, want in cases:
        check(f"unknown tech: {lab!r}", a._unknown_tech_answer({"label": lab, "type": typ, "options": opts}, p), want)


if __name__ == "__main__":
    for t in (t_matcher, t_bank, t_verify, t_gate, t_entry_and_plan, t_unknown_tech):
        print(f"--- {t.__name__}")
        t()
    print("all passed" if not FAILS else f"{len(FAILS)} FAILED")
    sys.exit(1 if FAILS else 0)
