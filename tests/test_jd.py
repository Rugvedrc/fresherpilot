"""Reading the whole job post (jobs/jd.py + llm_filter second read) and one e-mail per job. Offline: python -m tests.test_jd"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAILS.append(name)


def t_contacts() -> None:
    from fresherpilot.jobs import jd
    from fresherpilot.jobs import llm_filter as L

    for t in ("a@x.in", "hr@x.ai", "jobs@x.co.in", "talent@x.technology", "me.two+cv@sub.x.io", "q@x.museum"):
        check(f"e-mail any ending: {t}", jd.contacts(f"Let's connect: {t}, thanks")["emails"], [t])
    for t, plain in (("talent[at]nimbus[dot]co[dot]in", "talent@nimbus.co.in"), ("hr (at) nimbus.io", "hr@nimbus.io"), ("hr at nimbus dot ai", "hr@nimbus.ai")):
        check(f"hidden e-mail: {t}", [L._plain_email(e) for e in jd.contacts("reach " + t)["emails"]], [plain])
    for t in ("+91 98765 43210", "9876543210", "98765-43210", "022-2345 6789"):
        check(f"phone, any wording: {t}", len(jd.contacts("telephone " + t)["phones"]), 1)
    for t in ("Salary 300000-500000", "2024-2026", "500,000 users", "version 3.11.2", "5-10 years"):
        check(f"not a phone: {t}", jd.contacts(t)["phones"], [])


def _post() -> tuple[str, list[str]]:
    sents = [f"Sentence number {i} talks about area {chr(97 + i % 26)}{chr(97 + i // 26)} of the product and how the group handles it." for i in range(90)]
    rule = "People who have just finished college should kindly look elsewhere for now."
    sents.insert(47, rule)
    sents.append("Let's connect: talent@nimbus.technology")
    return "\n".join(sents), sents


def t_split() -> None:
    from fresherpilot.jobs import jd

    text, sents = _post()
    a, b = jd.split(text, 1700)
    check("first part within its limit", len(a) <= 1700, True)
    check("the contact is in the first part", "talent@nimbus.technology" in a, True)
    check("every sentence is in exactly one part", [s for s in sents if (s in a) + (s in b) != 1], [])
    check("a short post is sent whole, nothing left", jd.split("Short post.", 1700), ("Short post.", ""))


def t_merge() -> None:
    from fresherpilot.jobs import llm_filter as L

    f = {"employment_type": "full_time", "min_years_required": None, "freshers_welcome": False, "seniority": "unclear", "role_type": "software_development",
         "needs_postgrad": False, "experience_evidence": ""}
    job = {"title": "Python Developer", "description": "x"}
    r = {"n": 1, "fresh": "no", "yrs": None, "emp": "silent", "sen": "silent", "pg": False, "ev": "Recent passouts will not be shortlisted"}
    rest = "Blah. Recent passouts will not be shortlisted. Blah."
    m = L.merge_rest(f, r, rest)
    check("a hidden ban changes the decision", (L.decide(f, job)[0], L.decide(m, job)[0]), ("keep", "reject"))
    check("an invented quote changes nothing", L.merge_rest(f, r, "Something else entirely."), {**f, "rest": "read"})
    check("the ban needs the second reader", L.claims_of(f, m), {"rules_out_no_experience", "years_required"})
    check("a skill sentence is never a ban", L._confirmed({"about": "skill_or_work_done", "says": "rules_out_no_experience"}), "none")
    check("a career sentence is", L._confirmed({"about": "career_status", "says": "rules_out_no_experience"}), "rules_out_no_experience")
    check("years read from words need the second reader", (L._wordy({**f, "min_years_required": 1, "experience_evidence": "Strong skills in Python"}),
                                                          L._wordy({**f, "min_years_required": 2, "experience_evidence": "2+ years"})), (True, False))
    check("senior by board label: the rest is not paid for", L.needs_rest(f, {"title": "X", "experience": "Director"}), False)


def t_worker() -> None:
    """The Worker's copy gives the same split."""
    if not shutil.which("node"):
        print("skip worker parity (no node)")
        return
    from fresherpilot.jobs import jd

    root = Path(__file__).resolve().parent.parent
    tmp = Path(tempfile.mkdtemp())
    src = (root / "cloud/src/jd.js").read_text(encoding="utf-8")
    line = next(x for x in src.split("\n") if x.startswith("import W"))
    (tmp / "jd.mjs").write_text(src.replace(line, 'import fs from "fs"; const W = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));'), encoding="utf-8")
    text = _post()[0]
    (tmp / "in.json").write_text(json.dumps(text), encoding="utf-8")
    (tmp / "run.mjs").write_text('import fs from "fs"; import {split} from "./jd.mjs"; process.stdout.write(JSON.stringify(split(JSON.parse(fs.readFileSync(process.argv[3],"utf8")),1700)))', encoding="utf-8")
    out = subprocess.run(["node", str(tmp / "run.mjs"), str(jd.WEIGHTS), str(tmp / "in.json")], capture_output=True, text=True, encoding="utf-8")
    check("worker split = laptop split", json.loads(out.stdout or "null"), list(jd.split(text, 1700)))


def t_mail() -> None:
    from fresherpilot.apply import autoapply as A
    from fresherpilot.outreach import messages

    real, messages.log = messages.log, lambda: []
    try:
        job, copy = {"uid": "Indeed:1", "title": "Python Dev"}, {"uid": "LinkedIn:2", "title": "Python  dev"}
        check("first run may mail", A._claim_mail(job, ["HR@x.in", "hr@x.in"]), ["hr@x.in"])
        check("a second run at the same time may not", A._claim_mail(job, ["hr@x.in"]), [])
        check("nor the same role from another board", A._claim_mail(copy, ["hr@x.in"]), [])
        check("another role may", A._claim_mail({"uid": "Indeed:3", "title": "Data Engineer"}, ["hr@x.in"]), ["hr@x.in"])
        A._release_mail(job, ["hr@x.in"])
        messages.log = lambda: [{"to": "hr@x.in", "uid": "Indeed:1", "role": "Python Dev", "ok": True, "channel": "email"}]
        check("after it was sent: never again", A._claim_mail(job, ["hr@x.in"]), [])
        post = "Write to talent[at]nimbus[dot]ai"
        plan = A._instruction_plan({"description": post, "apply_instructions": {"summary": "x", "links": [], "emails": [], "subject_line": "", "send_cv_to": ["talent@nimbus.ai", "fraud@nimbus.ai"]}})
        check("address chosen by meaning; unsafe inbox dropped", plan["emails"], ["talent@nimbus.ai"])
    finally:
        messages.log = real
        A._mailing.clear()


if __name__ == "__main__":
    from fresherpilot.core import users

    users.local_token()
    for t in (t_contacts, t_split, t_merge, t_worker, t_mail):
        t()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)
