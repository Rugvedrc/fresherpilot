"""AI tailoring: job post + users/<id>/me.json -> builder params -> resume_builder.build() -> PDF.

The AI only chooses CONTENT (headline role/terms, summary, skills per row incl. `near` skills the job asks for, which
bullets in which order and how they are worded, which projects and achievements). The template and every guard rail
live in resume_builder; anything the AI invents beyond the file is refused there and the original is used.

Cache: users/<id>/tailored/<uid>.json = {key, path, info}; the PDF lives in users/<id>/resumes/.
Switch: users/<id>/tailor_prefs.json {"on": true} -> uploads (extension / company-site runner) use the tailored file.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fresherpilot.apply import me as me_file
from fresherpilot.apply import resume_builder as rb

PROMPT_VERSION = 4
JD_CHARS = 5000
_lock = threading.Lock()


def _udir() -> Path:
    from fresherpilot.core import users

    return users.path("x").parent


def prefs_path() -> Path:
    return _udir() / "tailor_prefs.json"


def is_on() -> bool:
    try:
        return bool(json.loads(prefs_path().read_text(encoding="utf-8")).get("on"))
    except (OSError, ValueError):
        return False


def set_on(on: bool) -> bool:
    from fresherpilot.core import users

    users.write_atomic(prefs_path(), json.dumps({"on": bool(on)}))
    return bool(on)


def master_path() -> Path:
    return me_file.path()


def _jd_full(job: dict[str, Any]) -> str:
    from fresherpilot.jobs.ranker import strip_html

    return strip_html(str(job.get("description") or ""))


def _jd(job: dict[str, Any]) -> str:
    """The most informative JD_CHARS of the WHOLE post (was: its first 5000 characters)."""
    from fresherpilot.jobs import jd

    return re.sub(r"\s+", " ", jd.focus(_jd_full(job), JD_CHARS)).strip()


def _safe(uid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", uid)[:90] or "job"


def cache_key(d: dict[str, Any], job: dict[str, Any]) -> str:
    raw = json.dumps([PROMPT_VERSION, {k: d[k] for k in ("experience", "projects", "skills", "achievements", "resume")},
                      job.get("title"), job.get("company"), _jd(job),
                      (rb.TEMPLATE_DIR / "template.html").stat().st_mtime], ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


SIMILAR = 0.8          # share of the skills two posts have in common (Jaccard) from which one resume serves both
SIMILAR_MIN = 4        # fewer recognised skills than this = too little to compare: a new resume
SIMILAR_DAYS = 21
# Stacks that are not yours still make two "SDE" posts different (Java + Docker + SQL is not Python + Docker + SQL)
OTHER_STACKS = ("java", "spring", "spring boot", "kotlin", "c#", ".net", "asp.net", "c++", "golang", "rust", "scala", "php", "laravel", "ruby", "rails",
                "node.js", "nodejs", "express", "angular", "vue", "swift", "flutter", "android", "ios", "salesforce", "sap", "servicenow", "kubernetes",
                "terraform", "kafka", "spark", "snowflake", "databricks", "power bi", "tableau", "embedded", "verilog", "selenium", "cobol", "mainframe")


def _base_key(d: dict[str, Any]) -> str:
    """Everything a resume depends on except the job: a resume made from older facts / prompt / template is never reused."""
    raw = json.dumps([PROMPT_VERSION, {k: d[k] for k in ("experience", "projects", "skills", "achievements", "resume")},
                      (rb.TEMPLATE_DIR / "template.html").stat().st_mtime], ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def signature(d: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    """What a tailored resume can react to: the headline role for the title and which of YOUR skills (rows, also known, near) the WHOLE post names."""
    sk = d["skills"]
    names = [i for r in sk["rows"] for i in r["items"]] + list(sk.get("also_know") or []) + list(sk.get("near") or {}) + list(sk.get("form_only") or []) + list(OTHER_STACKS)
    text = f"{job.get('title') or ''}\n{_jd_full(job)}".lower()
    found = set()
    for n in names:
        forms = {n.lower(), re.sub(r"\s*\(.*?\)", "", n).strip().lower()}
        forms |= {re.sub(r"s$", "", x) for x in forms if len(x) > 4}
        if any(x and re.search(r"(?<![a-z0-9+#])" + re.escape(x) + r"(?:s)?(?![a-z0-9+#])", text) for x in forms):
            found.add(n.lower())
    return {"role": rb.pick_role("", str(job.get("title") or ""), d["resume"]["roles_allowed"], "")
            or re.sub(r"[^a-z0-9]+", " ", str(job.get("title") or "").lower()).strip(), "skills": sorted(found)}


def alike(a: dict[str, Any], b: dict[str, Any]) -> float:
    """0-1; 0 when the headline roles differ or a post names too few of your skills."""
    x, y = set(a.get("skills") or []), set(b.get("skills") or [])
    if a.get("role") != b.get("role") or min(len(x), len(y)) < SIMILAR_MIN:
        return 0.0
    return len(x & y) / len(x | y)


def find_similar(tdir: Path, base: str, sig: dict[str, Any], uid: str) -> dict[str, Any] | None:
    """The most alike earlier resume (no AI call, no new PDF); reused ones never count as a source (no drifting chains)."""
    best, score = None, 0.0
    for p in tdir.glob("*.json"):
        try:
            if time.time() - p.stat().st_mtime > SIMILAR_DAYS * 86400:
                continue
            info = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if info.get("base") != base or info.get("reused_from") or info.get("uid") == uid or not Path(info.get("path") or "x").is_file():
            continue
        n = alike(sig, info.get("sig") or {})
        if n >= SIMILAR and n > score:
            best, score = info, n
    return {**best, "reused_from": best["uid"], "similarity": round(score, 2)} if best else None


def _prompt(d: dict[str, Any], job: dict[str, Any]) -> str:
    r = d["resume"]
    lim = r.get("limits", {})
    L = ["YOUR FILE (the only facts you may use):", "default summary: " + rb.plain(r["default"]["summary"]),
         "allowed headline roles: " + " | ".join(r["roles_allowed"]), "skill rows (label: items):"]
    L += [f"- {x['label']}: {', '.join(x['items'])}" for x in d["skills"]["rows"]]
    if d["skills"].get("also_know"):
        L.append("also known (may be added to a row): " + ", ".join(d["skills"]["also_know"]))
    near = d["skills"].get("near") or {}
    L.append("NEAR skills (add one to the fitting row ONLY if the job asks for it; it is justified by the skill after =): "
             + "; ".join(f"{k}={'/'.join(v)}" for k, v in near.items()))
    L.append("experience (fixed order; bullets numbered; [[...]] = locked metric phrase):")
    for e in d["experience"]:
        L.append(f"[{e['id']}] {e['title']} at {e.get('resume_employer') or e['employer']}")
        L += [f"  {i}. {rb._norm(b).replace('**', '')}" for i, b in enumerate(e["bullets"])]
    L.append("projects:")
    for p in d["projects"]:
        L.append(f"[{p['id']}] {p['name']} (tech: {p['tech']})")
        L += [f"  {i}. {rb._norm(b).replace('**', '')}" for i, b in enumerate(p["bullets"])]
    L.append("achievements: " + " | ".join(f"[{a['id']}] {rb.plain(a['text'])}" for a in d["achievements"]))
    L.append("claims (with numbers) allowed in the summary, copied exactly (no other numbers): " + " | ".join(r.get("summary_metrics", [])))
    facts = "\n".join(L)
    return f"""{facts}

JOB: {job.get('title')} at {job.get('company')}
{_jd(job)}

Choose the resume CONTENT for this job (the layout is fixed). An ATS scores keyword overlap; a recruiter reads it in 10 seconds.
RULES (code checks every one; anything that breaks them is thrown away):
- Facts only from the file. Never invent a tool, number, employer, duty or result.
- A number may appear only inside its [[locked phrase]] copied exactly (e.g. "~1 hour per model to ~5 seconds for multiple models"; never "per model").
- Every bullet rewords exactly ONE original (its number in "from"); never merge two. Tools/names in it only if that original bullet names them (near skills go in the skills
  rows, headline terms or summary, never into a bullet: a bullet says what was USED there). Reword toward the job's language otherwise.
- Each bullet ONE line: <= 115 characters. Start with a strong verb. 1-3 **bold** phrases (the ones this job cares about).
- summary: <= 2 lines (<= 260 characters), start with the role and "(B.E. IT, 2026)", lead with what the job needs most, 2-5 **bold** phrases.
- role: one allowed headline role closest to the job. terms: 4-6 skills (file or near skills) most important for this job.
- skills: every row label, items most relevant first ({lim.get('skill_items_per_row', [3, 12])[0]}-10 per row, one line each); add NEAR skills the job asks for to the fitting row;
  you may drop items irrelevant to this job.
- experience: for every role id, {lim.get('experience_bullets', [2, 4])[0]}-{lim.get('experience_bullets', [2, 4])[1]} bullets, most relevant first, as {{"from": <original number>, "text": "<reworded or original>"}}.
- projects: the {lim.get('projects', [2, 4])[0]}-{lim.get('projects', [2, 4])[1]} most relevant project ids in order, each with 1-3 bullets like above.
- achievements: 2-4 ids, most relevant first.
- matched: up to 12 job requirements the resume shows. missing: up to 8 important job requirements the file does NOT support (honest).
Never list in missing anything from the file. The summary must fit THIS job (a backend / full stack / devops / data job does not open with Generative AI).
JSON only: {{"role":"","terms":[],"summary":"","skills":[{{"label":"","items":[]}}],"experience":{{"e1a":[{{"from":0,"text":""}}]}},
"projects":[{{"id":"","bullets":[{{"from":0,"text":""}}]}}],"achievements":[],"matched":[],"missing":[]}}"""


def _really_missing(d: dict[str, Any], items: Any) -> list[str]:
    """The AI's "missing" list without things the owner has (it listed "Prompt engineering", "Large Language Models (LLMs)")."""
    f = rb.Facts(d)
    have = {rb._sq(x) for x in list(f.skills.values()) + list(d["skills"].get("form_only") or [])}
    have |= {x[:-2] for x in have if x.endswith("js") and len(x) > 4}
    out = []
    for x in items if isinstance(items, list) else []:
        x = str(x)
        forms = [x, re.sub(r"\(.*?\)", "", x), *re.findall(r"\((.*?)\)", x)]
        if not any(rb._sq(v) in have for v in forms):
            out.append(x)
    return out[:8]


def _ask(prompt: str) -> dict[str, Any]:
    from fresherpilot.jobs import llm_filter

    return llm_filter.ask_json(prompt, max_tokens=5000, largest_first=True)


def tailor(job: dict[str, Any], uid: str = "", fresh: bool = False) -> dict[str, Any]:
    """Make (or reuse) the tailored resume of one job. -> {"pdf": Path, "info": {...}}. Raises on failure."""
    d = me_file.load()
    uid = uid or f"{job.get('source')}:{job.get('id')}"
    tdir = _udir() / "tailored"
    tdir.mkdir(exist_ok=True)
    meta = tdir / f"{_safe(uid)}.json"
    key = cache_key(d, job)
    if not fresh and meta.exists():
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            if info.get("key") == key and Path(info["path"]).exists():
                return {"pdf": Path(info["path"]), "info": info}
        except (ValueError, KeyError):
            pass
    if len(_jd(job)) < 200:
        raise ValueError("job description too short to tailor")
    base, sig = _base_key(d), signature(d, job)
    with _lock:   # inside the lock: two alike jobs queued together make one resume
        same = None if fresh else find_similar(tdir, base, sig, uid)
        if same:
            info = {**same, "key": key, "uid": uid, "title": job.get("title"), "company": job.get("company"), "sig": sig}
            meta.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"[tailor] {uid}: same resume as {same['reused_from']} ({same['similarity']:.0%} alike)", flush=True)
            return {"pdf": Path(info["path"]), "info": info}
        choice = _ask(_prompt(d, job))
        if not choice:
            raise RuntimeError("no AI answer (all keys busy?)")
        params = {k: choice.get(k) for k in ("role", "terms", "summary", "skills", "experience", "projects", "achievements")}
        params.update(company=job.get("company") or job.get("employer") or "", job_title=job.get("title") or "", uid=uid, jd=_jd_full(job))
        why = next((w for w in rb.clean(params, d)[1] if w.startswith("summary refused")), "")
        if why and params.get("summary"):   # one repair try, told exactly what was refused
            again = _ask(f"""This resume summary was refused by a fact check: {params['summary']}
Reason: {why}
Rewrite it: <= 260 characters, 2 sentences, start with "{params.get('role') or ''} (B.E. IT, 2026)", only words and facts
of this file, a number only inside one of these claims copied exactly: {' | '.join(d['resume'].get('summary_metrics', []))}.
File facts: {rb.plain(d['resume']['default']['summary'])} Skills: {', '.join(i for r in d['skills']['rows'] for i in r['items'])}.
No self-praise words (expert, proven, passionate). JSON: {{"summary": ""}}""")
            if again.get("summary"):
                params["summary"] = again["summary"]
        built = rb.build(params)
        data = built["data"]
        info = {"key": key, "base": base, "sig": sig, "uid": uid, "title": job.get("title"), "company": job.get("company"), "path": built["path"],
                "pages": built["pages"], "role": data["role"], "terms": data["terms"], "summary": rb.plain(data["summary"]),
                "skills_added": sorted({i for r in data["skills"] for i in r["items"]} - {i for r in d["skills"]["rows"] for i in r["items"]}),
                "projects": [p["id"] for p in data["projects"]],
                "matched": [str(x) for x in (choice.get("matched") or [])][:12],
                "missing": _really_missing(d, choice.get("missing")), "warnings": built["warnings"],
                "file_name": built["file_name"]}
        meta.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"pdf": Path(built["path"]), "info": info}


def cover_letter(job: dict[str, Any], uid: str = "") -> dict[str, Any]:
    """A one-page cover letter for a job that REQUIRES one (Nov 26: Newsweek's LinkedIn Easy Apply). Built by code from the job's tailored
    resume data, so every sentence is a fact that already passed the guards: the tailored summary, the top experience and project bullets
    word for word, the matched skills, and notice period / relocation from me.json. No free AI prose. -> {"pdf": Path, "file_name": str}"""
    import html as _h

    from playwright.sync_api import sync_playwright

    from fresherpilot.core import users

    uid = uid or f"{job.get('source')}:{job.get('id')}"
    t = tailor(job, uid)
    data = json.loads(Path(t["info"]["path"]).with_suffix(".json").read_text(encoding="utf-8"))["data"]
    d = me_file.load()
    prefs = d.get("job_preferences") or {}
    company = str(job.get("company") or job.get("employer") or "your company").strip()
    title = str(job.get("title") or "this role").strip()
    bullets = [b["text"] for e in data["experience"] for b in e["bullets"][:1]][:2] + [p["bullets"][0]["text"] for p in data["projects"][:1]]
    e = _h.escape
    avail = []
    if re.search(r"immediate", str(prefs.get("notice_period") or prefs.get("available_from") or ""), re.I):
        avail.append("I can join immediately")
    if str(prefs.get("willing_to_relocate") or "").lower().startswith("yes"):
        avail.append("I am open to relocation")
    contact = " | ".join(c["text"] for c in d["resume"]["contact"])
    summary = data["summary"]   # a resume summary has no subject ("Software Engineer (B.E. IT, 2026) building ..."): first person for a letter
    if not re.match(r"^\W*(I|My)\b", rb.plain(summary)):
        art = "an" if re.match(r"^\W*[AEIOU]", rb.plain(summary)) else "a"
        summary = f"I am {art} " + summary
    data = {**data, "summary": summary}
    body = (f"<p>Dear Hiring Team at {e(company)},</p>"
            f"<p>I am writing to apply for the <b>{e(title)}</b> position at {e(company)}. {rb._bold_html(data['summary'])}</p>"
            f"<p>Some of the work most relevant to this role:</p><ul>{''.join(f'<li>{rb._bold_html(b)}</li>' for b in bullets)}</ul>"
            f"<p>Skills that match this role: {e(', '.join(data['terms']))}." + (f" {e(' and '.join(avail))}." if avail else "") + "</p>"
            f"<p>My resume is attached with more detail. Thank you for your time and consideration.</p>"
            f"<p>Sincerely,<br><b>{e(data['name'])}</b><br>{e(contact)}</p>")
    if not rb._FONTS:
        rb._FONTS.append(rb._font_css())
    page_html = (f"<!doctype html><html><head><meta charset='utf-8'><style>{rb._FONTS[0]}@page{{size:A4;margin:0}}"
                 "body{font-family:'Source Sans 3',Calibri,sans-serif;font-size:10.5pt;line-height:15pt;padding:22mm 22mm;color:#000}"
                 "p{margin:0 0 10pt} ul{margin:0 0 10pt;padding-left:16pt} li{margin-bottom:4pt} b{font-weight:700}</style></head>"
                 f"<body>{body}</body></html>")
    folder = users.path("cover_letters")
    folder.mkdir(exist_ok=True)
    out = folder / f"{_safe(uid)}.pdf"
    with rb.PW_LOCK, sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        try:
            pg = b.new_page()
            pg.set_content(page_html, wait_until="load")
            out.write_bytes(pg.pdf(format="A4", print_background=True, prefer_css_page_size=True))
        finally:
            b.close()
    return {"pdf": out, "file_name": d["resume"]["name"].replace(" ", "_") + "_Cover_Letter.pdf"}


def prewarm(jobs: list[dict[str, Any]]) -> None:
    """Tailored resumes of the jobs about to be applied, made in the background (switch on only)."""
    if not is_on() or not jobs:
        return
    from fresherpilot.core import users

    def run() -> None:
        for j in jobs[:12]:
            try:
                tailor(j, j.get("uid") or "")
            except Exception as exc:  # noqa: BLE001
                print(f"[tailor] prewarm {j.get('uid')}: {exc}")

    users.thread(run)


def upload_copy(job: dict[str, Any], uid: str) -> str:
    """A copy of the job's tailored resume under the master's file name (for runners that upload a file); '' = master."""
    if not is_on():
        return ""
    try:
        r = tailor(job, uid)
        dest = Path(tempfile.mkdtemp(prefix="fp_resume_")) / (r["info"].get("file_name") or "Resume.pdf")
        shutil.copy(r["pdf"], dest)
        return str(dest)
    except Exception as exc:  # noqa: BLE001
        print(f"[tailor] {uid}: {exc}; using the master resume")
        return ""
