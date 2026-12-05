"""Workday pipeline WITHOUT the AI (owner, Nov 20: "create a separate pipeline for Workday: many fields and their answers are already known").

Workday application pages share a standard structure across tenants:
  My Information -> My Experience -> Application Questions -> Voluntary Disclosures (-> Self Identify) -> Review
Their repeatable sections use fixed field names (jobTitle, companyName, location, currentlyWorkHere, workExperience-N--startDate-dateSectionMonth-input,
schoolName, degree, gradeAverage, url, linkedInAccount ...), so the candidate's work history / education / links are typed by CODE from the profile.
Everything else goes through the answer bank (`answers.resolve`: first name, phone, "how did you hear", authorisation, EEO ...). Only when a REQUIRED
field is still empty afterwards is the page handed back to the AI planner (`"ai"`), which also takes over when the same page repeats.

step(run, snap) -> None (did something: look at the page again) | (status, detail) (run finished) | "ai" (hand this page to the AI)."""
from __future__ import annotations

import re
from typing import Any

from . import actions as act
from .answers import match_option, resolve
from .classify import FINAL, NEXT
from .snap import locate, snapshot

MAX_WORK = 3          # work-history entries typed (the most recent ones)
# Skills typed into a Workday "Type to Add Skills" box, in this order; only the ones the resume really mentions (Run._supported), at most MAX_SKILLS.
# Nov 24 Genpact: the box was required, left to the AI, and its "Python" was refused by the strict one-row matcher (several Python rows) -> 10 min loop.
CORE_SKILLS = ["Python", "Machine Learning", "SQL", "Deep Learning", "FastAPI", "PyTorch", "TensorFlow", "Natural Language Processing",
               "Pandas", "NumPy", "Scikit-learn", "Docker", "Git", "Flask", "Data Analysis"]
MAX_SKILLS = 5
_SKILL_BOX = re.compile(r"skill", re.I)
_STEP_WORDS = re.compile(r"my information|my experience|application questions|voluntary disclosures|self[- ]identify|review", re.I)
_WORK_FIELD = re.compile(r"^(jobTitle|companyName|location|currentlyWorkHere|workExperience-\d+--(startDate|endDate|roleDescription).*)$")
_EDU_FIELD = re.compile(r"^(schoolName|degree|gradeAverage|education-\d+--.*|firstYearAttended|lastYearAttended)$")


def is_workday(host: str) -> bool:
    return bool(re.search(r"myworkday(jobs|site)\.com$", host or ""))


def handles(snap: dict) -> bool:
    """A Workday APPLICATION step (not the sign-in chooser, the job page or a loading shell)."""
    text = " ".join(snap.get("headings", [])) + " " + snap.get("text", "")[:600]
    return is_workday(snap.get("host", "")) and bool(_STEP_WORDS.search(text)) and len([f for f in snap["fields"] if f["label"].strip()]) >= 1


# ------------------------------------------------------------------ small helpers
def _norm(x: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(x or "").lower()).strip()


def _groups(snap: dict, anchor: str, member: re.Pattern) -> list[list[dict]]:
    """Fields of one repeatable section in page order, one list per entry (a new entry starts at the anchor field).
    The anchor / members are found by the standard field NAME (jobTitle, schoolName ...) or, when a tenant names them differently, by LABEL."""
    anchor_label = {"jobTitle": r"^job title\b", "schoolName": r"^(school|university|college|institution)\b|school or university"}.get(anchor, "$^")
    member_label = {"jobTitle": r"^(company|employer|location|from|to|role description|i currently work here)\b",
                    "schoolName": r"^(degree|field of study|overall result|gpa|grade|first year|last year|year|from|to)\b"}.get(anchor, "$^")
    out: list[list[dict]] = []
    for f in snap["fields"]:
        n, lab = f.get("name") or "", f["label"].strip()
        if n == anchor or (re.search(anchor_label, lab, re.I) and f["kind"] in ("text", "combo")):
            out.append([f])
        elif out and (member.match(n) or re.search(member_label, lab, re.I)) and f["kind"] != "file":
            out[-1].append(f)
    return out


def _by_name(group: list[dict], pat: str) -> dict | None:
    """A field of a group by its standard name, else by its label (tenants differ)."""
    hit = next((f for f in group if re.search(pat, f.get("name") or "")), None)
    if hit:
        return hit
    lab = {r"^jobTitle$": r"^job title", r"^companyName$": r"^(company|employer)", r"^schoolName$": r"^(school|university|college|institution)",
           r"^degree$": r"^degree", r"^gradeAverage$": r"gpa|overall result|^grade", r"startDate": r"^from", r"endDate": r"^to\b", r"roleDescription$": r"role description",
           r"^currentlyWorkHere$": r"currently work", r"firstYearAttended": r"first year", r"lastYearAttended": r"last year"}.get(pat)
    return next((f for f in group if lab and re.search(lab, f["label"], re.I)), None) if lab else None


def _set_text(run, snap: dict, f: dict | None, value: str) -> bool:
    """Type a value unless the field already holds exactly that (idempotent: the page is re-read after every action)."""
    if not f or not value or f.get("disabled") or f.get("readonly"):
        return False
    if _norm(f.get("value")) == _norm(value):
        return False
    if f["kind"] in ("combo", "select"):   # a search / list dropdown (School on some tenants, Country...): its own widget code, not typing into a box
        return bool(run.set_field(snap, f, value))
    return act.set_text(run.page, locate(snap, f["id"]), value)


def _click_add(run, section_re: str) -> bool:
    """The "Add" / "Add Another" button of one section (Work Experience / Education / Websites ...): the nearest heading above the button names it.
    Capped per section and run (4): a section whose new block is not recognised must never be grown without end (Nov 20: nine empty education blocks)."""
    adds = run.__dict__.setdefault("_wd_adds", {})
    if adds.get(section_re, 0) >= 4:
        return False
    try:
        tagged = run.page.evaluate(
            """(re_) => { const rx = new RegExp(re_, 'i'); document.querySelectorAll('[data-fp-add]').forEach((e) => e.removeAttribute('data-fp-add'));
               for (const b of document.querySelectorAll('button')) {
                 if (!/^add( another)?$/i.test((b.innerText || '').trim())) continue;
                 let c = b.parentElement;
                 for (let i = 0; i < 8 && c; i++, c = c.parentElement) {
                   const h = c.querySelector('h1,h2,h3,h4,h5,legend,[data-automation-id*=Title],[data-automation-id*=title]');
                   if (h) { if (rx.test(h.innerText || '')) { b.setAttribute('data-fp-add', '1'); return true; } break; }
                 }
               }
               return false; }""", section_re)
        if tagged:
            adds[section_re] = adds.get(section_re, 0) + 1
            act.click(run.page, run.page.locator("[data-fp-add]").first)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _delete_extra(run, section_re: str, n: int) -> int:
    """Remove `n` surplus blocks of a section (empty blocks left in a saved draft would keep the page from saving): the LAST delete button of the section."""
    done = 0
    for _ in range(n):
        try:
            hit = run.page.evaluate(
                """(re_) => { const rx = new RegExp(re_, 'i'); document.querySelectorAll('[data-fp-del]').forEach((e) => e.removeAttribute('data-fp-del'));
                   const found = [];
                   for (const b of document.querySelectorAll('button,[role=button]')) {
                     const t = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '')).trim();
                     if (!/^(delete|remove)\b/i.test(t) && !/delete/i.test(b.getAttribute('data-automation-id') || '')) continue;
                     let c = b.parentElement;
                     for (let i = 0; i < 8 && c; i++, c = c.parentElement) {
                       const h = c.querySelector('h1,h2,h3,h4,h5,legend,[data-automation-id*=Title],[data-automation-id*=title]');
                       if (h) { if (rx.test(h.innerText || '')) found.push(b); break; }
                     }
                   }
                   if (!found.length) return false; found[found.length - 1].setAttribute('data-fp-del', '1'); return true; }""", section_re)
            if not hit:
                break
            act.click(run.page, run.page.locator("[data-fp-del]").first)
            run.page.wait_for_timeout(500)
            try:   # a confirmation window ("Delete this entry?")
                c = run.page.locator("[role=dialog] button, [data-automation-id*=confirm] button").filter(has_text=re.compile(r"^(delete|yes|confirm|ok|remove)$", re.I)).first
                if c.is_visible(timeout=800):
                    act.click(run.page, c)
            except Exception:  # noqa: BLE001
                pass
            run.page.wait_for_timeout(500)
            done += 1
        except Exception:  # noqa: BLE001
            break
    return done


_SECTION_TITLE = re.compile(r"^\s*(technical |professional |work |academic |key )?(projects?|achievements?|skills?|education|profile|summary|"
                            r"experience|certifications?|awards?|publications?|internships?|languages?|interests?|hobbies|declaration)\s*$", re.I)


def _delete_bogus_work(run, snap: dict) -> int:
    """Workday's "autofill from resume" turns resume SECTION HEADINGS into jobs ("TECHNICAL PROJECTS", "TECHNICAL ACHIEVEMENTS": Bristol Myers
    Squibb, Nov 26: the planner may not press Delete, so the page could never be saved; 9 min stuck). Delete exactly those entries, each with ITS
    OWN Delete button (found from its title box): real jobs are never touched, and the surplus rule no longer removes the wrong (last) block."""
    done = 0
    for g in _groups(snap, "jobTitle", _WORK_FIELD):
        title = _by_name(g, r"^jobTitle$") or g[0]
        if not _SECTION_TITLE.match(str(title.get("value") or "")):
            continue
        try:
            ok = run.page.evaluate("""(fp) => {
                const el = document.querySelector(`[data-fp="${fp}"]`); if (!el) return false;
                let c = el.parentElement;
                for (let i = 0; i < 12 && c; i++, c = c.parentElement) {
                  const b = [...c.querySelectorAll('button,[role=button]')].find((x) => /^(delete|remove)\\b/i.test(((x.getAttribute('aria-label') || '') + ' ' + (x.innerText || '')).trim())
                                                                                  || /delete/i.test(x.getAttribute('data-automation-id') || ''));
                  if (b) { if (c.querySelectorAll('[data-automation-id*=jobTitle], input[name=jobTitle]').length > 1) return false; b.setAttribute('data-fp-del', '1'); return true; }
                }
                return false; }""", title["id"])
            if not ok:
                continue
            act.click(run.page, run.page.locator("[data-fp-del]").first)
            run.page.wait_for_timeout(500)
            try:
                c = run.page.locator("[role=dialog] button, [data-automation-id*=confirm] button").filter(has_text=re.compile(r"^(delete|yes|confirm|ok|remove)$", re.I)).first
                if c.is_visible(timeout=800):
                    act.click(run.page, c)
            except Exception:  # noqa: BLE001
                pass
            run.page.wait_for_timeout(500)
            run.log(f"workday: deleted the resume-parsed entry '{title.get('value')}' (a section heading, not a job)")
            return 1   # the page changed: the caller looks again (ids are re-stamped per snapshot)
        except Exception:  # noqa: BLE001
            continue
    return done


def _degree_option(options: list[str], degree: str) -> str:
    """The list row for a degree. The exact degree first (Bachelor of Engineering), then the degree LEVEL row only when exactly ONE row is that
    level and names no other field ("Bachelor's Degree" yes; "Bachelor of Arts" never stands for B.E.: Nov 24 audit). Several candidates = ''."""
    exact = match_option(degree, options)
    if exact:
        return exact
    d = degree.lower()
    level = r"bachelor" if re.search(r"b\.?\s?e\b|b\.?\s?tech|bachelor", d) else r"master" if re.search(r"master|m\.?\s?tech|\bm\.?\s?e\b", d) else \
        r"diploma" if "diploma" in d else r"high school|secondary|xii|12|hsc"
    # a level row is generic ("Bachelor's", "Bachelors Degree", "Bachelor's or equivalent"), not another subject ("Bachelor of Arts / Commerce / Science")
    generic = [o for o in options if re.search(level, o, re.I) and not re.search(r"\bof\b|\bin\b|arts|commerce|science|business|law|medicine|education", o, re.I)]
    return generic[0] if len(generic) == 1 else ""


# ------------------------------------------------------------------ the repeatable sections
def _fill_work(run, snap: dict) -> str:
    """Returns "added" (clicked Add: look again), "filled" (typed something) or "" (nothing to do)."""
    entries = [e for e in (run.profile.get("experience") or []) if e.get("title") and e.get("employer")][:MAX_WORK]
    groups = _groups(snap, "jobTitle", _WORK_FIELD)
    if not entries and not groups:
        return ""
    if _delete_bogus_work(run, snap):
        return "added"   # look at the page again
    if len(groups) > len(entries) and entries and _delete_extra(run, r"work experience|employment|where have you worked|work history|experience", len(groups) - len(entries)):
        run.log("workday: removed surplus work-experience blocks")
        return "added"
    if len(groups) < len(entries):
        if _click_add(run, r"work experience|employment|where have you worked|work history|experience"):
            run.log(f"workday: adding work-experience block {len(groups) + 1} of {len(entries)}")
            run.page.wait_for_timeout(900)
            return "added"
    typed = 0
    for g, e in zip(groups, entries):
        typed += bool(_set_text(run, snap, _by_name(g, r"^jobTitle$"), e["title"]))
        typed += bool(_set_text(run, snap, _by_name(g, r"^companyName$"), e["employer"]))
        cur = _by_name(g, r"^currentlyWorkHere$")
        if cur is not None and bool(cur.get("checked")) != bool(e.get("current")):
            act.set_checkbox(run.page, locate(snap, cur["id"]), bool(e.get("current")))
            typed += 1
        for key, pat in (("start", r"startDate"), ("end", r"endDate")):
            f = _by_name(g, pat)
            if not f or (key == "end" and e.get("current")):
                continue
            want = f"{e.get(key + '_month', '')}/{e.get(key + '_year', '')}".strip("/") if e.get(key + "_year") else str(e.get(key) or "")
            have = re.sub(r"\D", "", str(f.get("value") or ""))
            if want and re.sub(r"\D", "", want).lstrip("0") != have.lstrip("0"):
                typed += bool(act.set_text(run.page, locate(snap, f["id"]), want))
        desc = _by_name(g, r"roleDescription$")
        if desc is not None and not (desc.get("value") or "").strip() and e.get("summary"):
            typed += bool(act.set_text(run.page, locate(snap, desc["id"]), str(e["summary"])[:900]))
    return "filled" if typed else ""


def _fill_education(run, snap: dict) -> str:
    entries = [e for e in (run.profile.get("education") or []) if e.get("institution")][:1]   # the highest degree: school-level rows are not asked for
    groups = _groups(snap, "schoolName", _EDU_FIELD)
    if not entries and not groups:
        return ""
    if len(groups) > max(len(entries), 1) and _delete_extra(run, r"education|schools? attended|where did you (study|go to school)|degree", len(groups) - max(len(entries), 1)):
        run.log("workday: removed surplus education blocks")
        return "added"
    if len(groups) < len(entries):
        if _click_add(run, r"education|schools? attended|where did you (study|go to school)|degree"):
            run.log("workday: adding the education block")
            run.page.wait_for_timeout(900)
            return "added"
    typed = 0
    for g, e in zip(groups, entries):
        typed += bool(_set_text(run, snap, _by_name(g, r"^schoolName$"), e["institution"]))
        deg = _by_name(g, r"^degree$")
        if deg is not None and not (deg.get("value") or "").strip():
            opts = deg.get("options") or act.read_combo_options(run.page, locate(snap, deg["id"]))
            pick = _degree_option(opts, str(e.get("degree") or "Bachelor"))
            if pick and act.apply_answer(run.page, snap, deg, {"value": pick, "source": "workday"}):
                typed += 1
        gpa = e.get("cgpa") or ""
        typed += bool(_set_text(run, snap, _by_name(g, r"^gradeAverage$"), str(gpa)))
        typed += bool(_set_text(run, snap, _by_name(g, r"firstYearAttended"), str(e.get("start_year") or "")))
        typed += bool(_set_text(run, snap, _by_name(g, r"lastYearAttended"), str(e.get("end_year") or "")))
    return "filled" if typed else ""


def _fill_links(run, snap: dict) -> int:
    """Website URL rows already on the page get the candidate's own links (LinkedIn, GitHub, portfolio); a LinkedIn box gets LinkedIn."""
    links = run.profile.get("links") or {}
    pool = [links.get(k) for k in ("linkedin", "github", "portfolio") if links.get(k)]
    typed = 0
    for f in snap["fields"]:
        n = f.get("name") or ""
        if n == "linkedInAccount" and links.get("linkedin"):
            typed += bool(_set_text(run, snap, f, links["linkedin"]))
        elif n == "url" and pool and not (f.get("value") or "").strip():
            typed += bool(_set_text(run, snap, f, pool.pop(0)))
        elif n == "url" and (f.get("value") or "").strip() in pool:
            pool.remove(f["value"].strip())
    return typed


# ------------------------------------------------------------------ the page
def _generic(run, snap: dict, skip: set[str]) -> int:
    """Every other field: the answer bank (no AI). Dropdown options are read first so the answer is a real row."""
    fields = [f for f in snap["fields"] if f["id"] not in skip and f.get("name") not in ("skills--skills",)]
    for f in fields:
        if f["kind"] == "combo" and not f["value"] and not f["options"] and f["required"]:
            try:
                if not act._wd_multi(locate(snap, f["id"])):
                    f["options"] = act.read_combo_options(run.page, locate(snap, f["id"]))
            except Exception:  # noqa: BLE001
                pass
    try:
        ans = resolve(fields, run.profile, run.job, lambda *_a, **_k: None)   # no AI here: what the bank does not know is left for the AI page
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for f in fields:
        a = ans.get(f["id"])
        if not a or not a.get("value") or f.get("disabled") or f.get("readonly"):
            continue
        try:
            if f["kind"] in ("text", "email", "tel", "number", "date", "textarea", "code"):
                n += bool(_set_text(run, snap, f, str(a["value"])))
            elif act.apply_answer(run.page, snap, f, a):
                n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


def fill_known(run, snap: dict) -> str:
    """CODE-ONLY filling for the agent loop (agent.py): what the profile answers for sure is typed (Workday work / education / links /
    skills blocks, then the answer bank on every portal) and a clearly named resume slot gets the resume. It NEVER presses Next / Submit /
    Apply (the decider does that after reading the page). Returns 'added' (an Add click drew a new block: look again), 'filled' or ''."""
    acted = 0
    skip: set[str] = set()
    if handles(snap):
        try:   # a wrong skill chip saved in the draft by an earlier run is removed before anything else (Genpact Dec 5)
            run._prune_unsupported_skills()
        except Exception:  # noqa: BLE001
            pass
        for fn in (_fill_work, _fill_education):
            r = fn(run, snap)
            if r == "added":
                return "added"
            acted += r == "filled"
        for g in _groups(snap, "jobTitle", _WORK_FIELD) + _groups(snap, "schoolName", _EDU_FIELD):
            skip |= {f["id"] for f in g}
        acted += bool(_fill_links(run, snap))
        sk_ids, sk_n = _fill_skills(run, snap)
        skip |= sk_ids
        acted += sk_n
        skip |= {f["id"] for f in snap["fields"] if (f.get("name") or "") in ("url", "linkedInAccount")}
    acted += _generic(run, snap, skip)
    for f in snap["fields"]:   # a slot NAMED resume / CV (never an unnamed or photo box: the decider chooses those)
        name = f"{f.get('heading') or ''} {f.get('label') or ''} {f.get('name') or ''}"
        if (f["kind"] == "file" and not f["value"] and re.search(r"resume|\bcv\b|curriculum", name, re.I)
                and not re.search(r"cover|photo|image|picture|transcript", name, re.I) and not run._file_done(f) and not run._resume_listed(snap)):
            try:
                ok = act.upload(run.page, locate(snap, f["id"]), run.resume)
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                run._uploaded = getattr(run, "_uploaded", set()) | {(f["label"] or f["name"]).strip().lower()}
                run.log(f"resume uploaded by code ({(f['label'] or 'file')[:30]})")
                run.page.wait_for_timeout(2000)
                acted += 1
            break
    return "filled" if acted else ""


def chooser(run, snap: dict):
    """Workday's sign-in chooser / bare landing page (no AI): Google first once, else 'Sign in with email'. Returns None when it acted,
    'no' when the page is not one of these."""
    r = step(run, snap, chooser_only=True)
    return "no" if r == "ai" else r


def step(run, snap: dict, chooser_only: bool = False):
    # Workday's sign-in chooser ("Sign in with Apple / Google / LinkedIn / email"): always the e-mail one, no AI call and no "still loading" wait
    if is_workday(snap.get("host", "")) and not [f for f in snap["fields"] if f["label"].strip() and f["kind"] != "combo"]:
        em = next((b for b in snap["buttons"] if re.match(r"^sign in with email$|^continue with email$", b["text"].strip(), re.I) and not b["disabled"]), None)
        from . import google_login

        # Owner, Nov 20: "if the sign in with google option is there use my google account": Google FIRST, once per run; if it does not work the
        # e-mail sign-in below takes over (the page is the same chooser again).
        if google_login.has_google(snap) and not run.__dict__.get("_google_tried"):
            run._google_tried = True
            r = google_login.sign_in(run, snap)
            if r is None:
                return None
            run.log(f"Google sign-in did not work ({str(r[1])[:90]}): using the e-mail sign-in instead")
            return None
        if em:
            run.press(snap, em)
            run.settle(500)
            return None
    if is_workday(snap.get("host", "")) and not [f for f in snap["fields"] if f["label"].strip() and f["kind"] != "combo"] \
            and any(re.match(r"^sign ?in$", b["text"].strip(), re.I) for b in snap["buttons"]) and getattr(run, "_wd_draw_waits", 0) < 6 \
            and not any(re.match(r"^(apply|apply now|apply manually|continue application|autofill with resume|use my last application)$", b["text"].strip(), re.I)
                        for b in snap["buttons"]):   # a JOB page (header "Sign In" + its own Apply) is not a sign-in page: no 25 s wait (Dec 5 Ensemble, Amadeus)
        run._wd_draw_waits = getattr(run, "_wd_draw_waits", 0) + 1   # a bare Workday landing page: the sign-in options draw a few seconds later
        run.log(f"workday: the sign-in options are not drawn yet, waiting ({run._wd_draw_waits}/6)")
        run.page.wait_for_timeout(2500)
        return None
    if chooser_only or not handles(snap):
        return "ai"
    seen = run.__dict__.setdefault("_wd_state", {})
    key = snap.get("title", "")[:30] + "|" + str(len(snap["fields"]))
    seen[key] = seen.get(key, 0) + 1
    if seen[key] > 3:   # the same page again and again: let the AI look at it
        return "ai"
    acted = 0
    skip: set[str] = set()
    for fn in (_fill_work, _fill_education):
        r = fn(run, snap)
        if r == "added":
            return None
        acted += r == "filled"
    for g in _groups(snap, "jobTitle", _WORK_FIELD) + _groups(snap, "schoolName", _EDU_FIELD):
        skip |= {f["id"] for f in g}
    acted += bool(_fill_links(run, snap))
    sk_ids, sk_n = _fill_skills(run, snap)
    skip |= sk_ids
    acted += sk_n
    skip |= {f["id"] for f in snap["fields"] if (f.get("name") or "") in ("url", "linkedInAccount")}
    acted += _generic(run, snap, skip)
    if acted:
        run.log(f"workday: filled {acted} field(s) by rules")
        return None if _grew(run, snap) else _move_or_ai(run)
    return _move_or_ai(run)


def _fill_skills(run, snap: dict) -> tuple[set[str], int]:
    """A Workday skills search box (name skills--skills / label "Type to Add Skills") gets the resume-backed core skills by code."""
    ids: set[str] = set()
    added = 0
    for f in snap["fields"]:
        if f["kind"] != "combo" or not (f.get("name") == "skills--skills" or _SKILL_BOX.search(f["label"] or "")):
            continue
        ids.add(f["id"])
        loc = locate(snap, f["id"])
        if not f.get("required") or not act._wd_multi(loc) or act.selected_items(loc):
            continue   # optional (skipped for speed), not a search box, or it already holds skills
        want = [s for s in CORE_SKILLS if run._supported(s)][:MAX_SKILLS]
        got = [s for s in want if act.wd_add_skill(run.page, loc, s)]
        added += len(got)
        run.log(f"workday skills: added {got}" + (f", not found in the list: {[s for s in want if s not in got]}" if len(got) < len(want) else ""))
    return ids, added


def _grew(run, snap: dict) -> bool:
    """Answering a field (Country...) reveals more fields: look again before moving on."""
    try:
        run.page.wait_for_timeout(500)
        return len(snapshot(run.page)["fields"]) > len(snap["fields"])
    except Exception:  # noqa: BLE001
        return False


def _move_or_ai(run):
    """Required field still empty or an error showing -> the AI page; else press Save and Continue / Next / Review / Submit."""
    sn = snapshot(run.page)
    # An empty resume slot (the "Autofill with Resume" page, or a Resume/CV section) gets the resume BEFORE the page is left: the rules used to treat an
    # optional file box as nothing to do and pressed Continue with no file (Nov 24, NCR: autofill never got the resume).
    from .engine import file_slot_is_resume
    errs = " ".join(sn.get("errors") or []).lower()
    for f in sn["fields"]:
        # the page itself says THIS file box is required and empty: upload, whatever an earlier page with the same label got (Nov 24 Genpact:
        # "Upload a file (5MB max)" on the Autofill page and again on My Experience; the second was skipped as already done -> required error loop)
        flagged = f["kind"] == "file" and not f["value"] and bool(f["label"]) and f["label"].strip().lower()[:25] in errs
        if f["kind"] == "file" and not f["value"] and (flagged or (not run._file_done(f) and not run._resume_listed(sn))) and file_slot_is_resume(f):
            try:
                ok = act.upload(run.page, locate(sn, f["id"]), run.resume)
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                run._uploaded = getattr(run, "_uploaded", set()) | {(f["label"] or f["name"]).strip().lower()}
                run.log(f"resume uploaded ({(f['label'] or 'file')[:30]})")
                run.page.wait_for_timeout(2500)   # Workday reads the resume and pre-fills the next pages
                sn = snapshot(run.page)
            else:
                run.log("resume upload did not register on this page")
            break
    missing = [f for f in sn["fields"] if f["required"] and f["kind"] not in ("password", "file")
               and ((not f["value"]) if f["kind"] != "checkbox" else not f.get("checked"))]
    if missing or sn["errors"]:
        run.log("workday: " + (", ".join(f["label"][:28] for f in missing[:4]) or "an error") + " still open: the AI looks at this page")
        return "ai"
    # Dec 4 audit: this used to PRESS Submit / Next by itself whenever no required FIELD was empty. It submitted a "Join Our Talent Community"
    # form (ICON) and a talent-profile form (Genpact) no model had read, and pressed OpenAI's Submit with two Yes/No pill questions unanswered
    # (pills are buttons, not fields). Code fills what it knows; the decision to move on is the AI's, made after reading the page.
    run._precheck_before_move()
    return "ai"
