"""AI-driven page handling: ONE call per page returns a batch PLAN, executed by element id.

The AI sees: the goal, ALL candidate facts (every education / work entry, skills, resume), the portal memory (facts + its own running
notes), the recent history (what was done and what each step led to) and the current page with an id for every field and button.
It answers with a list of actions on those ids, e.g. set f3 "...", set f4 "...", tick f7, click b2. The engine executes them in
order, stops at the first click (the page changes), re-observes, and asks again. Hard checks stay OUTSIDE the AI (`check_plan`):
known ids only, no Cancel/Back/Delete, never a final Submit while a required field is empty, skills ticked only if the resume says so.
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import brain
from .answers import FORM_ONLY_LINE, form_only

ACTS = ["set", "tick", "click", "upload", "code", "link", "wait", "ask", "done", "stop"]

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["r"], "properties": {"r": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["note", "actions"],
    "properties": {
        "note": {"type": "string"},
        "actions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["do", "id", "value", "why"],
            "properties": {"do": {"type": "string", "enum": ACTS}, "id": {"type": "string"}, "value": {"type": "string"}, "why": {"type": "string"}}}}}}}}}

_CORE = (
    "You operate a browser to complete ONE job application for the candidate, as a careful, efficient human would. Each turn you get the GOAL, the "
    "candidate's FACTS, the PORTAL MEMORY, the HISTORY (what you did before and what each step led to) and the CURRENT PAGE (every field and button has an id).\n"
    "Return a PLAN: a short list of actions on those ids, executed in order. Actions: set (id of a text/select/radio/date field; value = what to enter; "
    "for a choice copy the option text), tick (checkbox id; value 'true' or 'false'), click (button/link id; the plan stops after a click because the page "
    "changes), upload (file id: the resume), code (the page wants an e-mailed code: the system reads it from Gmail, no id), link (an e-mailed "
    "verification link is needed), wait (page loading), ask (a required fact is NOT in the facts: value = what is missing), done (the application is "
    "submitted / confirmed), stop (cannot proceed safely).\n"
    "Also return 'note': one line for your future self (what is done / what is next).\n"
    "How to work:\n"
    "- Fill EVERY empty required field and every optional field the facts answer, in ONE plan, and END THE SAME PLAN with the click that moves on (never set the "
    "same field id twice in one plan; Save and Continue / Next / Continue; prefer them over 'Save as Draft'). Do not re-set fields that already hold the right value.\n"
    "- Read the page ERRORS and the HISTORY: fix the cause of an error instead of repeating the same click; never repeat an action that did not change the page.\n"
    "- Facts only: NEVER invent employers, degrees, dates, years of employment, certifications, numbers, links or legal yes/no answers. The job posting's own "
    "city / company / title are NOT facts about the candidate (never put them into his work history or education). A missing optional fact => leave the field empty. "
    "Values already in the form (a saved portal profile, an earlier attempt) can be WRONG: compare every filled value with the facts and correct any that differ. A missing fact => ask. "
    "Identity documents and licences (passport, driving licence, visa, clearance) not in the facts: leave an optional one empty; for a required one use 'ask'. "
    "Marketing: opt-ins for e-mail campaigns, newsletters, job alerts, SMS, talent-community messages are always NO / unticked (the application never needs them). "
    "Gender/diversity: the facts' diversity answers.\n"
    "- LIST VALUES: choose only a row that MEANS the fact (the same thing written differently: a renamed city Chhatrapati Sambhajinagar = Aurangabad, "
    "Bengaluru = Bangalore; B.E. = Bachelor of Engineering). A row that is merely SIMILAR is wrong (Kerala is not Karnataka, Master's is not Bachelor's, "
    "Indiana is not India). If no row means the fact: a REQUIRED field takes 'Other' / 'Not listed' when the list offers it, otherwise use ask (say what "
    "is missing); an OPTIONAL field stays empty. A list marked 'partial' was not read completely: give the fact's own text, the system searches the list. "
    "Never repeat a value that did not work.\n"
    "- Apply ONLY to the job named in the GOAL. If the page shows a different job (another title), do NOT apply to it and do NOT pick one from 'all jobs' "
    "lists: go back to the goal job's own page, or stop with the reason.\n"
    "- Location / notification / cookie prompts on the page: allow location (or 'Not now' if there is no Allow), accept essential cookies, and carry on.\n"
    "- HOW TO START: when the page offers several ways in, prefer 'Autofill / apply with resume' (upload the resume) over 'Use my last application', "
    "over 'Apply as guest', over 'Apply manually'; never 'Save as draft'.\n"
    "- Fields marked [no readable question] are never filled: you cannot know what they ask.\n"
    "- Click the final Submit only on the last review/submit page and only when no required field is empty. After a submit, read the page: 'done' only if "
    "it confirms the application was received; otherwise fix what it complains about.\n"
    "- Never click Cancel, Back, Delete, Withdraw, social sign-ins, ads. Sign-in / account creation are handled by the system, not by you.")

# Blocks added only when the page needs them (each one costs ~100-250 tokens on EVERY call otherwise).
_BLOCKS = {
    "repeat": (
        "- REPEATABLE SECTIONS (education, work experience, projects, languages...): the candidate has N entries of each (see facts). Enter ALL of them, "
        "most recent first. Entry k goes into block k: fill ONLY the blocks that exist on the page NOW (one entry per block, in order); if fewer blocks than "
        "entries and an 'Add ...' button exists, END the plan with the Add click (the new empty block appears next turn). Never put two entries into one block "
        "or enter an entry twice. Before leaving the page every block must hold an entry. Use your note to track the count.\n"),
    "ratings": (
        "- SELF-RATINGS / PROFICIENCY (the owner's instruction: present him at his best, this is a job application): any 'rate yourself', skill level, "
        "proficiency or confidence question gets a confident, favourable answer: on /10 give 8 for his core stack (Python, AI/ML, data, backend, problem solving, "
        "DSA) and 7 for any other skill on the resume; never below 6 for a skill the resume mentions; on /5 give 4; on level lists pick Advanced for the core "
        "stack, Intermediate/Proficient otherwise, never Beginner/lowest for a skill he lists. Count project and internship use as experience with a skill. "
        "Fill every optional field the facts can answer (links, summary, why-us, strengths, notice period, expected salary) and write free-text answers strong "
        "and specific from his real projects, internships and skills. Skills neither the resume nor the ALSO USES line mentions stay honest.\n"),
    "dates": (
        "- DATES: month/year dropdowns are separate fields (their label says which date). A work entry whose end month equals its start month (the Intern "
        "entry, 07/2026 to 07/2026) is entered as it is; if the page rejects it (end must be after start, same month not accepted, error on the end date), "
        "use that entry's end_month_alt / end_year_alt (August 2026) and carry on. Do not retry the rejected value.\n"),
    "skills": "- Technology/skill checkboxes: tick only those the resume text mentions or the ALSO USES line lists. 'None of the above' only if nothing applies.\n",
}
SYSTEM = _CORE + "\n" + "".join(_BLOCKS.values())   # the full text (tests / tools); calls use build_system(snap)


def _page_blob(snap: dict) -> str:
    labels = " ".join(f"{f.get('label', '')}" for f in snap.get("fields", []))
    btns = " ".join(b.get("text", "") for b in snap.get("buttons", []))
    return f"{labels} {btns} {' '.join(snap.get('headings', []) or [])}".lower()


def build_system(snap: dict) -> str:
    """The core prompt plus only the blocks this page needs."""
    blob = _page_blob(snap)
    fields = snap.get("fields", [])
    use = []
    if re.search(r"\badd (another |more )?(education|experience|employment|work|project|language|school|job|position|qualification)|\badd\b", " ".join(b.get("text", "") for b in snap.get("buttons", [])).lower()) \
            or re.search(r"education|school|university|degree|employer|job title|work experience|employment history|company name|project", blob):
        use.append("repeat")
    if any(f.get("kind") == "textarea" for f in fields) or re.search(r"\brate\b|\bscale\b|proficien|skill level|confiden|rating|out of|/10|/5|\bwhy\b|describe|tell us|cover|strength|summary|about (you|yourself)|years of experience|how many years|experience (with|in)", blob):
        use.append("ratings")
    if any(re.search(r"^\s*(from|to)\b|\bdate\b|\bmonth\b|\byear\b|\bstart\b|\bend\b|\bperiod\b|\bduration\b", str(f.get("label", "")).lower()) for f in fields):
        use.append("dates")
    if sum(1 for f in fields if f.get("kind") == "checkbox") >= 4:
        use.append("skills")
    return _CORE + ("\n" + "".join(_BLOCKS[k] for k in use) if use else "")


def needs_resume(snap: dict) -> bool:
    """The resume text (~900 tokens) is only needed for essays, skill boxes and skill / experience questions."""
    fields = snap.get("fields", [])
    if any(f.get("kind") == "textarea" for f in fields) or sum(1 for f in fields if f.get("kind") == "checkbox") >= 4:
        return True
    return bool(re.search(r"skill|technolog|\btools?\b|framework|programming|project|summary|about (you|yourself)|\bwhy\b|describe|cover|strength|achievement|experience (with|in)|years of|\brate\b|proficien", _page_blob(snap)))


def _clean(obj: Any) -> Any:
    """Drop empty values, duplicates of the same date (start + start_month + start_year...) and bookkeeping keys, so the facts stay short."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("start_month", "start_year", "end_month", "end_year", "start_derived", "current") and ("start" in obj or "end" in obj) and k != "current":
                continue
            v = _clean(v)
            if v in ("", None, [], {}, False):
                continue
            out[k] = v
        return out
    if isinstance(obj, list):
        return [x for x in (_clean(i) for i in obj) if x not in ("", None, [], {})]
    return obj


def _j(obj: Any) -> str:
    return json.dumps(_clean(obj), ensure_ascii=False, separators=(",", ":"))


def facts_text(profile: dict[str, Any], limit_resume: int = 3500) -> str:
    p, j = profile.get("personal", {}), profile.get("job_preferences", {})
    edu, exp = profile.get("education") or [], profile.get("experience") or []
    j = dict(j)
    for k in ("current_ctc_lpa", "current_fixed_salary", "current_salary"):   # portals reject 0 ("must be greater than 0"): the owner's rule is to enter 1
        if k in j and str(j[k]).strip() in ("", "0", "0.0", "none", "None", "nil", "NA", "N/A"):
            j[k] = "1"
    lines = [f"Name: {p.get('full_name')} ({p.get('first_name')} {p.get('last_name')}); email {p.get('email')}; phone {p.get('phone_country_code')} {p.get('phone')}; "
             f"address: {p.get('address')}, {p.get('city')}, {p.get('state')}, {p.get('country')} {p.get('pincode')}; DOB {p.get('date_of_birth')}; gender {p.get('gender')}; nationality {p.get('nationality')}",
             f"Links: {_j(profile.get('links') or {})}",
             f"Preferences: {_j(j)}",
             "SALARY RULE: the candidate is a fresher with no salary, but portals refuse 0. For ANY current / last / ending / fixed / variable salary field enter 1 (never 0, never blank); expected salary comes from Preferences.",
             f"Diversity / EEO answers: {_j(profile.get('diversity') or {})}",
             f"Saved answers: {_j(profile.get('custom_answers') or {})}",
             f"EDUCATION ({len(edu)} entries, most recent first): {_j(edu)}",
             f"WORK EXPERIENCE ({len(exp)} entries, most recent first): {_j(exp)}"]
    if form_only(profile):
        lines.append(FORM_ONLY_LINE.format(", ".join(form_only(profile))))
    if limit_resume:
        lines.append(f"RESUME TEXT:\n{(profile.get('resume_text') or '')[:limit_resume]}")
    return "\n".join(lines)


def page_view(snap: dict) -> str:
    out = [f"URL: {snap.get('url', '')[:150]}", f"TITLE: {snap.get('title', '')[:80]}", f"HEADINGS: {snap.get('headings', [])[:5]}"]
    if snap.get("errors"):
        out.append(f"ERRORS: {[e[:160] for e in snap['errors'][:5]]}")
    out.append("FIELDS (id [kind] label | value | options):")
    for f in snap.get("fields", [])[:80]:
        val = (f.get("value") or "")
        val = "✓" if f.get("checked") else (val[:40] if val else "")
        complete = f.get("kind") == "select" or f.get("options_complete")
        opts = (f" | options{'' if complete else ' (partial: only the rows shown were read)'}: {[o[:70] for o in f['options'][:60]]}") if f.get("options") else ""
        flags = ("REQUIRED " if f.get("required") else "") + ("INVALID " if f.get("invalid") or f.get("error") else "")
        sec = f" (section '{f['section'][:40]}', entry {int(f.get('entry') or 0) + 1})" if f.get("section") else ""
        q = f"'{f['label'][:90]}'" if f.get("q_conf") != "none" else "[no readable question]"
        out.append(f"  {f['id']} [{f['kind']}] {flags}{q}{sec} | value: {val!r}{opts}")
    out.append("BUTTONS / LINKS (id 'text'):")
    out += [f"  {b['id']} '{b['text'][:50]}'{' (disabled)' if b.get('disabled') else ''}{' (SELECTED: already chosen, do not click again)' if b.get('pressed') else ''}"
            for b in snap.get("buttons", [])[:40]]
    out.append("PAGE TEXT: " + re.sub(r"\s+", " ", snap.get("text", ""))[:900])
    out.append(aria_block(snap))
    return "\n".join(x for x in out if x)


def aria_block(snap: dict) -> str:
    """On a page that did not move / shows errors: the browser's own accessibility tree, which keeps what the flat list loses (which
    question a Yes/No button belongs to, pressed/checked/expanded state, icon-only buttons, the open dialog). Not on normal pages: tokens."""
    from . import cloud
    a = snap.get("aria") or ""
    if not a or not (cloud.hard or snap.get("errors")):
        return ""
    return ("ACCESSIBILITY TREE (the browser's own view; when it disagrees with the lists above about a value, a state or which question a "
            "control belongs to, trust the tree; act on ids from the lists):\n" + a[:4000])


def history_text(mem: dict[str, Any], n: int = 8) -> str:
    rows = [f"{i + 1}. [{h.get('page', '')[:50]}] {h.get('action', '')[:140]} => {h.get('result', '')[:150]}" for i, h in enumerate(mem["history"][-n:])]
    return "\n".join(rows) or "(nothing yet)"


def ask_ai(ai, job: dict, profile: dict, mem: dict[str, Any], snap: dict) -> dict | None:
    user = (f"CANDIDATE FACTS:\n{facts_text(profile, 3500)}\n\n"
            f"GOAL: apply to '{job.get('title', '')}' at '{job.get('company', '')}'.\n\n"
            f"PORTAL MEMORY: facts={json.dumps(mem['facts'], ensure_ascii=False)[:700]}; your notes: {mem.get('notes', '(none)')}\n\n"
            f"FILES: the candidate's resume (PDF) IS available. To attach it use do=upload with the id of the resume/CV file field (any 'Attach resume / Upload CV' control). "
            f"Never ask for the resume or say you are waiting for it.\n"
            f"DEFAULTS (never use ask for these): 'current company / employer' = his most recent employer in the facts, else 'Fresher'; 'current title' = his most recent "
            f"role, else 'Fresher'; 'LinkedIn/portfolio' left empty if not in the facts and optional; 'how did you hear' = 'Company website' / 'Job board'; "
            f"a required free-text with no fact = a short honest line from his real projects. EXPERIENCE fields: a NUMBER of years/months with a tool or in a role he has "
            f"not worked in professionally = 0 (if the page rejects 0, type 1); a text box asking for his experience = 'Fresher, no full-time experience yet; hands-on with "
            f"<that skill> through projects and internships, eager to learn on the job'. SALARY: follow the SALARY RULE in the facts (current = 1, expected as in the facts). "
            f"When the page shows an error on a field after your answer, change the value in the direction the error asks (end date equal to start date -> end = one month "
            f"later; value too low -> next higher) instead of repeating it. Use ask for a REQUIRED fact that is not in the facts and is not one of these defaults "
            f"(a government ID, a reference's details, a date or number the facts do not hold): never make one up.\n\n"
            f"HISTORY:\n{history_text(mem)}\n\nCURRENT PAGE:\n{page_view(snap)}")
    res = None
    for attempt in (0, 1):
        try:
            res = ai(SYSTEM, user, SCHEMA)   # one fixed system text + facts first = the same prefix on every call (prompt cache)
            break
        except Exception as exc:  # noqa: BLE001
            # Dec 4 audit: big stuck pages (aria tree added) failed on every Groq key and ended the run in the rules filler ("Couldn't answer").
            # The failure is logged and the page is asked again WITHOUT the aria tree and with a shorter resume text.
            print(f"   ai plan call failed ({type(exc).__name__}: {str(exc)[:100]}), prompt {len(user)} chars", flush=True)
            if attempt == 0:
                small = dict(snap)
                small["aria"] = ""
                user = user.replace(facts_text(profile, 3500), facts_text(profile, 1200)).replace(page_view(snap), page_view(small))
    item = res[0] if isinstance(res, list) and res else None
    return item if isinstance(item, dict) and isinstance(item.get("actions"), list) else None


FINAL_BTN = re.compile(r"^(submit( (my )?application)?|send application|finish|complete application|confirm and submit|apply)$", re.I)
# INFO_LINK: informational links are never part of applying (Dec 4: privacy policy / "know about accommodation" were clicked and the run
# left the form). Used by the planner, the fallback AI, the vision step and the extension's agent (autoapply.NEVER_CLICK / eyes.NEVER).
INFO_LINK = r"privacy|terms (of|and) (use|service|conditions)|terms ?& ?conditions|cookie|legal notice|\bpolic(y|ies)\b|accommodat|accessibility|equal (employment )?opportunit|\beeo\b|know (more|about)|learn more|read more|\bhelp\b|\bfaq|about us|disclaimer|data protection|gdpr|candidate (data|privacy)|fraud|scam|recruitment fraud|contact us|careers? home|our (culture|values|benefits)|life at "
BLOCKED = re.compile(r"cancel|back|delete|withdraw|discard|remove|google|facebook|linkedin|apple|sign ?out|log ?out|" + INFO_LINK, re.I)


# removing a file / attachment / chip is how a wrong upload or a wrong pick is undone (Dec 4 Experian: the resume landed in "Upload profile image" and the
# AI's correct "Delete file" was refused). Withdraw / delete application / delete account stay forbidden.
UNDO_OWN = re.compile(r"^(delete|remove|clear)\b(?!.*\b(application|account|profile)\b).*\b(file|attachment|upload|image|photo|document|resume|cv|item|selection|skill)\b|^(delete|remove)( file| attachment)?$", re.I)


REOPEN = re.compile(r"^(apply|apply now|apply here|apply online|easy apply|apply for (this|the) (job|position|role|vacancy|opening)|i'?m interested|start (your )?application)\b", re.I)


def _in_form(snap: dict) -> bool:
    """The page already shows the application form: 3+ fillable fields (or a modal form with 2+)."""
    n = sum(1 for f in snap.get("fields", []) if f.get("kind") not in ("checkbox",) and (f.get("label") or f.get("kind") == "file"))
    return n >= 3 or (bool(snap.get("dialog")) and n >= 2)


MOVE_BTN = re.compile(r"^(save and continue|save & continue|continue|next|next step|save and next|proceed|review|submit( (my )?application)?|send application|finish)$", re.I)


_FACT_LABEL = re.compile(r"\b(country|region code|phone code|country code|state|province|location|city|company|employer|organi[sz]ation|school|university|college|institution|field of study|major|job title|position title)\b", re.I)
_NEUTRAL = {"fresher", "n/a", "na", "none", "not applicable", "nil", "-"}


def _in_facts(value: str, facts: str) -> bool:
    """Every word of a short factual value must appear in the candidate's own facts / resume (nothing the job posting happens to say)."""
    words = re.findall(r"[a-z0-9]{3,}", value.lower())
    return not words or all(w in facts for w in words)


def _heal_id(i: str, table: dict, names) -> str:
    """The AI sometimes names an element ("email", "send", "Country") instead of giving its id. Resolve it to the ONE element whose label / name / text says
    the same (whole-word or containment), else '' (then the action is refused as before). Never guesses between several."""
    if i in table or not i:
        return i
    key = re.sub(r"[^a-z0-9]+", " ", str(i).lower()).strip()
    if not key:
        return ""
    exact = [k for k, o in table.items() if key in {re.sub(r"[^a-z0-9]+", " ", str(n).lower()).strip() for n in names(o) if n}]
    if len(exact) == 1:
        return exact[0]
    loose = [k for k, o in table.items() if any(len(key) >= 3 and (key in re.sub(r"[^a-z0-9]+", " ", str(n).lower()) or (len(str(n)) >= 3 and re.sub(r"[^a-z0-9]+", " ", str(n).lower()).strip() in key)) for n in names(o) if n)]
    return loose[0] if len(loose) == 1 else ""


_EDU_SEC = re.compile(r"educat|school|universit|college|academic|qualification|degree", re.I)
_WORK_SEC = re.compile(r"experience|employment|work history|career history|previous (job|employer)|professional", re.I)
_ENTRY_KEY = [   # (label regex, education key, experience key)
    (re.compile(r"school|universit|college|institut", re.I), "institution", None),
    (re.compile(r"company|employer|organi[sz]ation", re.I), None, "employer"),
    (re.compile(r"job title|position|designation|role title|^title$", re.I), None, "title"),
    (re.compile(r"\b(location|city)\b", re.I), "location", "location"),
]


def entry_fact(f: dict, profile: dict | None) -> tuple[bool, str]:
    """(applies, expected value) for a field inside a repeated education / work block: entry k must hold profile entry k's own fact, never
    another entry's (the first college / the home city written into every block: Nov 24 audit). applies=False = not such a field."""
    if not profile or not f.get("section"):
        return False, ""
    sec = f["section"]
    kind = "edu" if _EDU_SEC.search(sec) else "work" if _WORK_SEC.search(sec) else ""
    if not kind:
        return False, ""
    for rx, ek, wk in _ENTRY_KEY:
        if rx.search(f.get("label") or ""):
            key = ek if kind == "edu" else wk
            if not key:
                return False, ""
            rows = (profile.get("education") if kind == "edu" else profile.get("experience")) or []
            k = int(f.get("entry") or 0)
            return True, str((rows[k] if k < len(rows) else {}).get(key) or "")
    return False, ""


SKILLS_BOX = re.compile(r"skill|technolog|tools?\b|competenc|expertise", re.I)
SKILL_CAP = 5


def _cap_skills(acts: list[dict], snap: dict, feedback: list | None) -> list[dict]:
    """A skills box gets at most SKILL_CAP additions per plan, and none when it is optional (Dec 4, Genpact: a 34-action plan typed every skill into
    an optional "Type to Add Skills" box for ~2 min; the form reset and the run looped)."""
    fields = {f["id"]: f for f in snap.get("fields", [])}
    count: dict[str, int] = {}
    keep = []
    for a in acts:
        f = fields.get(a.get("id"))
        if a.get("do") == "set" and f and f.get("kind") == "combo" and SKILLS_BOX.search(str(f.get("label") or "")):
            if not f.get("required"):
                continue
            count[f["id"]] = count.get(f["id"], 0) + 1
            if count[f["id"]] > SKILL_CAP:
                continue
        keep.append(a)
    if len(keep) < len(acts) and feedback is not None:
        feedback.append(f"skills: optional skills boxes are left alone and at most {SKILL_CAP} skills go into a required one")
    return keep


def check_plan(plan: dict, snap: dict, supported, feedback: list | None = None, facts: str = "", city: str = "", profile: dict | None = None) -> list[dict]:
    """Keep only the actions that are possible and safe; drop the rest (reasons are logged by the caller)."""
    from . import entry
    from .choose import same_choice

    fields = {f["id"]: f for f in snap.get("fields", [])}
    buttons = {b["id"]: b for b in snap.get("buttons", [])}
    # Dec 4 audit (Micron): the "better way in" REWRITE swapped the AI's correct "Apply Now" for an "Upload resume" match-score widget. The ranking
    # stays advice in the prompt (HOW TO START); the AI's choice is never replaced by a heuristic it did not see.
    for a in plan["actions"]:   # a tick aimed at something that is not a checkbox (a file box, a text box) means the ONE unticked checkbox on the page
        if a.get("do") == "tick" and fields.get(a.get("id")) and fields[a["id"]]["kind"] not in ("checkbox", "radio"):
            boxes = [k for k, f in fields.items() if f["kind"] == "checkbox" and not f.get("checked")]
            if len(boxes) == 1:
                a["id"] = boxes[0]
    for a in plan["actions"]:   # an element named instead of id'd is resolved to the one it means (Quest Global chat, Allstate: "email", "send", "country")
        if a.get("do") in ("set", "tick", "upload") and a.get("id") not in fields:
            h = _heal_id(str(a.get("id", "")), fields, lambda f: [f.get("label"), f.get("name"), f.get("placeholder"), f.get("autocomplete")])
            lone = [k for k, f in fields.items() if f["kind"] not in ("file", "checkbox", "radio")]
            h = h or (lone[0] if len(lone) == 1 and a.get("do") == "set" else "")   # a chat box: ONE input takes every answer in turn
            if h:
                a["id"] = h
        elif a.get("do") == "click" and a.get("id") not in buttons:
            h = _heal_id(str(a.get("id", "")), buttons, lambda b: [b.get("text")])
            if h:
                a["id"] = h
    required_empty = [f for f in snap.get("fields", []) if f.get("required") and not f.get("value") and not f.get("checked") and f["kind"] not in ("file",)]
    out: list[dict] = []
    seen_set: set[str] = set()
    for a in plan["actions"]:
        do, i = a.get("do"), a.get("id", "")
        if do in ("set", "tick") and i in seen_set:   # two entries written into one block: keep the first value only
            out.append({**a, "do": "_dropped", "_drop": "the same field twice in one plan (first value kept)"})
            continue
        if do in ("set", "tick"):
            seen_set.add(i)
        if do in ("set", "tick", "upload"):
            f = fields.get(i)
            ok_e, want_e = entry_fact(f, profile) if (f and do == "set") else (False, "")
            if not f or (do == "set" and not str(a.get("value", "")).strip()):
                a["_drop"] = "unknown field or empty value"
            elif do in ("set", "tick") and f.get("q_conf") == "none":
                a["_drop"] = "the field's question cannot be read: not filling it by guessing"
            elif ok_e and not want_e:
                a["_drop"] = f"'{f['label'][:30]}' of entry {int(f.get('entry') or 0) + 1} in '{f.get('section', '')[:30]}': the profile has no such fact"
            elif ok_e and not same_choice(str(a.get("value", "")), want_e):
                a["value"] = want_e   # entry k of a repeated block gets profile entry k's own value, never another entry's
                if feedback is not None:
                    feedback.append(f"'{f['label'][:30]}' (entry {int(f.get('entry') or 0) + 1}) must be {want_e[:40]!r}")
            elif (do == "set" and f["kind"] in ("text", "textarea", "combo", "number") and not f["label"].strip() and not f.get("placeholder")
                  and not f.get("autocomplete") and len([g for g in fields.values() if not g["label"].strip()]) >= 2):
                # several controls with NO name at all: values would be assigned by position and land in the wrong boxes (Jansoft Zoho form, Nov 23: the phone went
                # into Email, an employer into State). Never fill what cannot be identified.
                a["_drop"] = "this field has no label: cannot tell what it is, not filling it"
                if feedback is not None and "no label" not in " ".join(feedback):
                    feedback.append("some fields have no readable label; do not fill them by guessing")
            elif (do == "set" and facts and f["kind"] in ("text", "combo", "select") and _FACT_LABEL.search(f["label"]) and len(str(a.get("value", ""))) <= 80
                  and str(a.get("value", "")).strip().lower() not in _NEUTRAL and not _in_facts(str(a.get("value", "")), facts)):
                # Nov 20: "Location: Hyderabad, India" was written into the candidate's work history: the JOB's city, not in his facts. Never invent a fact:
                # an optional field stays empty; a required location falls back to the candidate's own city.
                if f.get("required") and city and re.search(r"location|city", f["label"], re.I):
                    a["value"] = city
                else:
                    a["_drop"] = f"'{str(a.get('value'))[:30]}' is not in the candidate's facts (would be invented)"
            elif do == "tick" and str(a.get("value", "")).lower() in ("true", "yes", "1", "checked") and not supported(f["label"]):
                a["_drop"] = "the resume does not support ticking this"
            elif do == "upload" and f["kind"] != "file":
                a["_drop"] = "not a file field"
        elif do == "click":
            b = buttons.get(i)
            if not b or b.get("disabled"):
                a["_drop"] = "unknown or disabled button"
                if feedback is not None:   # tell the AI what CAN be clicked (a chat asking Yes / No while it kept pressing a greyed-out Send: Quest Global, Nov 23)
                    usable = [x["text"][:24] for x in snap.get("buttons", []) if not x.get("disabled") and x.get("text", "").strip() and not BLOCKED.search(x["text"])][:10]
                    feedback.append(f"that button is not clickable now ({(b or {}).get('text', 'unknown id')!r}); clickable buttons: {usable}. If a question is waiting, answer it with one of them")
            elif BLOCKED.search(b["text"]) and not UNDO_OWN.search(b["text"]):
                a["_drop"] = f"'{b['text']}' is not allowed"
            elif REOPEN.search(b["text"].strip()) and _in_form(snap):
                # Dec 4 (DataArt): the form was open in a pop-up, 4 fields filled, and the AI pressed the job page's "Apply for the job" behind
                # it: the form re-opened EMPTY and the run looped. Inside a form the way on is the form's own Send / Submit / Next.
                a["_drop"] = f"'{b['text']}' would re-open the application: the form is already open; fill it and press its own Send / Submit / Next"
                if feedback is not None:
                    feedback.append(a["_drop"])
            elif MOVE_BTN.match(b["text"].strip()) and required_empty:
                filled_now = {x["id"] for x in out if x.get("do") in ("set", "tick", "upload")}
                left = [f for f in required_empty if f["id"] not in filled_now]
                if left:
                    a["_drop"] = "required fields still empty: " + ", ".join(f["label"][:30] for f in left[:5])
                    if feedback is not None:
                        feedback.append(a["_drop"])
        if do == "click" and not a.get("_drop") and snap.get("errors") and MOVE_BTN.match(buttons[i]["text"].strip()):
            # The page is SHOWING errors: never press Next / Save / Submit on top of them (owner, Nov 23: "understand the error, don't rush to the next step").
            # Only when this same plan first changes something (a field is set / ticked / uploaded) may the button follow.
            changed = [x for x in out if x.get("do") in ("set", "tick", "upload")]
            if not changed:
                a["_drop"] = "the page shows errors; fix them first: " + " | ".join(e[:90] for e in snap["errors"][:3])
                if feedback is not None:
                    bad = [f["label"][:30] for f in snap.get("fields", []) if (f.get("invalid") or f.get("error")) and f["label"].strip()][:6]
                    feedback.append("do NOT press the button while errors are shown. Read them: " + " | ".join(e[:120] for e in snap["errors"][:4])
                                    + (f". Fields marked invalid: {bad}" if bad else "") + ". Change exactly the field each error names, then press the button.")
        if not a.get("_drop"):
            out.append(a)
        else:
            out.append({**a, "do": "_dropped"})
    out = _cap_skills(out, snap, feedback)
    return out
