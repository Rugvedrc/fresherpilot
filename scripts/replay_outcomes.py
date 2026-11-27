"""Which past "applied" results would the Nov 24 verifier NOT accept? (read-only: changes nothing)

python -m scripts.replay_outcomes            list them
python -m scripts.replay_outcomes --json     same, as JSON

The step log (autoapply_steps.jsonl) keeps the URL and the reason of every "done", not the page text, so this replays the rules that can be
decided from those: Naukri's company-site redirect (showAcp), a Naukri "done" judged from the page TITLE, Indeed's review step / "Preparing
review", Internshala "submitted once", Wellfound "form gone", and "already applied" right after our own refused attempt. Check each listed
job against the board's own Applied list (Naukri: My applies, Indeed: My jobs > Applied); a job that was NOT applied can be reset to "not
applied" in the app so auto-apply tries it again.
"""
from __future__ import annotations

import json
import re
import sys

RULES = [
    ("Naukri sent it to the company's website (showAcp): nothing was submitted", lambda r: "naukri.com/myapply/showacp" in r["url"].lower()),
    ("Naukri judged from the page title only ('Apply Confirmation' is also shown for refusals)",
     lambda r: "naukri.com" in r["url"] and re.search(r"title|apply confirmation page", r["reason"], re.I) and not re.search(r"applied to", r["reason"], re.I)),
    ("Indeed: 'done' on the review step / while 'Preparing review'",
     lambda r: "indeed.com" in r["url"] and (re.search(r"preparing review", r["reason"], re.I) or "review-module" in r["url"])),
    ("Internshala: 'submitted once' rule (no confirmation looked for)", lambda r: re.search(r"submitted once", r["reason"], re.I)),
    ("Wellfound: 'the form is gone' rule", lambda r: re.search(r"form is gone", r["reason"], re.I)),
]


def main() -> None:
    from fresherpilot.core import users

    users.set_current(users.session_user(users.local_token()))
    steps = [json.loads(x) for x in users.path("autoapply_steps.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    log = [json.loads(x) for x in users.path("autoapply_log.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    title = {e["uid"]: (e.get("title"), e.get("company")) for e in log if e.get("uid")}
    refused = {e["uid"] for e in log if e.get("uid") and re.search(r"not accepted|incomplete", str(e.get("detail") or ""), re.I)}
    out = []
    for r in steps:
        if r.get("action") != "done" or not r.get("uid"):
            continue
        r = {**r, "url": str(r.get("url") or ""), "reason": str(r.get("reason") or "")}
        why = next((w for w, f in RULES if f(r)), "")
        if not why and r["uid"] in refused and re.search(r"already applied", r["reason"], re.I):
            why = "'already applied' after our own attempt was refused as incomplete"
        if why:
            t, c = title.get(r["uid"], (None, None))
            out.append({"uid": r["uid"], "at": r.get("at"), "title": t, "company": c, "why": why, "url": r["url"][:120]})
    seen, uniq = set(), []
    for o in out:
        if o["uid"] not in seen:
            seen.add(o["uid"])
            uniq.append(o)
    if "--json" in sys.argv:
        print(json.dumps(uniq, ensure_ascii=False, indent=1))
        return
    print(f"{len(uniq)} job(s) were marked applied without the proof the verifier now requires:\n")
    for o in uniq:
        print(f"- {o['title'] or o['uid']} | {o['company'] or ''} | {str(o['at'])[:16]}\n    {o['why']}")


if __name__ == "__main__":
    main()
