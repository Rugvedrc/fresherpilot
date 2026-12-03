"""Resume builder: fixed template (resume_template/template.html, the owner's FlowCV layout) + content parameters -> PDF.

build(params) is the one entry point (also POST /api/resume/build). Every parameter is optional; anything missing comes
from the default resume in users/<id>/me.json. The layout never changes; only content slots are filled.

params = {
  "company": "Acme", "job_title": "Python Developer", "uid": "LinkedIn:123",          # names the file
  "role": "Python Developer",                       # one of me.resume.roles_allowed
  "terms": ["Python", "FastAPI", ...],              # 3-6 skills for the headline
  "summary": "Python Developer (B.E. IT, 2026) ...",# <= 2 lines, **bold** allowed
  "skills": [{"label": "Languages & Core CS", "items": ["Python", "SQL", ...]}, ...],   # labels of me.skills.rows
  "experience": {"e1a": [{"from": 1, "text": "..."}, ...], ...},   # bullets per role (from = index of the original)
  "projects": [{"id": "p3", "bullets": [{"from": 0, "text": "..."}]}, ...],   # 2-4 projects, in order
  "achievements": ["a1", "a3"],
}

Guard rails (code, after the AI):
- Skills / headline terms: only skills in me.json (rows + also_know) or a `near` skill whose base skill you have.
- Bullets: every bullet is a rewording of ONE original bullet (`from`, corrected when the text is clearly another one);
  tools / names only from THAT original (a role-wide check let "intent router" become "intent router with FastAPI, Qdrant");
  other words from me.json or plain resume verbs; numbers only inside that bullet's [[metric phrases]]. Refused = original.
- The headline role and the summary's first words are always the same role. `skills.form_only` (working knowledge the
  owner answers forms with but does not want on the resume) never reaches this file.
- Summary: words from me.json; numbers only inside me.resume.summary_metrics or any [[metric phrase]]; <= 2 lines.
- One line per bullet / skill row / headline, measured in the rendered page; overflows fall back to the original or
  lose their last item. The page must be one A4 page (then: fewer achievements / project bullets / projects).
"""
from __future__ import annotations

import base64
import copy
import html
import json
import re
import time
from pathlib import Path
from typing import Any

from fresherpilot.apply import me as me_file

TEMPLATE_DIR = Path(__file__).parent / "resume_template"
# ONE renderer at a time in this process: sync Playwright started in two threads at once (prewarm + an upload request) crashed python313.dll
# with an access violation (Nov 26 16:45, the app died silently). Every PDF render (resume, cover letter) takes this lock.
import threading as _threading
PW_LOCK = _threading.RLock()
A4_HEIGHT_PX = 1122.0   # 297 mm at 96 dpi

GENERIC = set("""
a an the and or of to in on for with by via from into over across at as using used use built build building
developed develop designed design implemented implement created create delivered deliver improved improve reduced
reduce cut cutting automated automate automating integrated integrate integrating deployed deploy shipped ship enabled
enable added add adding optimized optimised optimize optimise engineered engineer led drove drive achieved achieve
served serve serving processed process scaled scale secured secure tested test wrote write maintained maintain trained
train training analysed analyzed analyse analyze evaluated evaluate measured measure monitored monitor streamlined
streamline end real time real-time per while through that which its their this these those all multiple several
production internal offline online live new based driven powered workflow workflows pipeline pipelines system systems
service services application applications app apps tool tools platform solution solutions feature features data model
models backend back-end frontend front-end accelerated accelerating boosted boosting exposed exposing reached ensured ensuring enhanced
enhancing efficiently reducing backed api apis user users team teams product products performance latency accuracy
reliability quality efficiency speed cost costs usage time manual tracking hands-on experience experienced skilled
strong focus focused including include includes such like across both also well python-based ai-driven ml
""".split())
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#./&']*")
_TOK = re.compile(r"[a-z0-9]+(?:[.][0-9]+)*%?|[×²~]")


# ---------------------------------------------------------------- text helpers

def _norm(s: str) -> str:
    s = str(s or "").replace("‑", "-").replace("‐", "-").replace("⁠", "").replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip()


def plain(s: str) -> str:
    """Text without **bold** and [[metric]] marks."""
    return _norm(s).replace("**", "").replace("[[", "").replace("]]", "")


def _words(s: str) -> list[str]:
    out = [x.strip(".,;:'").lower() for w in _WORD.findall(plain(s)) for x in w.split("/")]   # "FastAPI/Flask" = two words
    return ["javascript" if x == "js" else x for x in out if x]


def _toks(s: str) -> str:
    return " " + " ".join(_TOK.findall(plain(s).lower().replace(",", ""))) + " "


def metrics_of(texts: list[str]) -> list[str]:
    return [m for t in texts for m in re.findall(r"\[\[(.+?)\]\]", _norm(t))]


def _numbers_ok(text: str, allowed: list[str]) -> str:
    """'' when every number in `text` sits inside one of the allowed phrases copied exactly; else the stray numbers."""
    rest = _toks(text)
    for ph in sorted(allowed, key=len, reverse=True):
        rest = rest.replace(_toks(ph), " | ")
    bad = [w for w in rest.split() if re.search(r"\d", w)]
    return " ".join(bad)


def _bold_html(s: str, metrics: list[str] | None = None) -> str:
    """**x** = bold; [[x]] (and the given locked metric phrases outside bold) are bold too, like the original."""
    s = _norm(s).replace("[[", "**").replace("]]", "**").replace("****", "")
    if metrics:
        segs = s.split("**")
        for i in range(0, len(segs), 2):
            for m in sorted({plain(x) for x in metrics}, key=len, reverse=True):
                if m and m in segs[i]:
                    segs[i] = segs[i].replace(m, "\x01" + m + "\x01", 1)
        s = "**".join(segs).replace("\x01", "**").replace("****", "")
    parts = html.escape(s).split("**")
    return "".join(f"<b>{p}</b>" if i % 2 else p for i, p in enumerate(parts))


# ---------------------------------------------------------------- the user's facts

class Facts:
    def __init__(self, d: dict[str, Any]):
        self.d = d
        self.r = d["resume"]
        self.experience = {e["id"]: e for e in d["experience"] if e.get("id")}
        self.projects = {p["id"]: p for p in d["projects"]}
        self.achievements = {a["id"]: a for a in d["achievements"]}
        self.rows = [r["label"] for r in d["skills"]["rows"]]
        have = [i for r in d["skills"]["rows"] for i in r["items"]] + list(d["skills"].get("also_know") or [])
        self.have = {h.lower(): h for h in have}
        near = d["skills"].get("near") or {}
        self.near = {k.lower(): k for k, bases in near.items() if any(b.lower() in self.have for b in bases)}
        self.skills = {**self.near, **self.have}
        self.vocab = set(_words(json.dumps({k: d[k] for k in ("experience", "projects", "achievements", "education", "resume")}, ensure_ascii=False)))
        self.vocab |= set(_words(json.dumps([have, list(near)] , ensure_ascii=False)))   # not form_only
        # tool names that must come from the bullet itself, however they are written
        self.tools = {w for h in have + list(near) if len(h.split()) == 1 for w in _words(h)} | {
            w for p in d["projects"] for t in str(p.get("tech") or "").split(",") if len(t.split()) == 1 for w in _words(t)}
        self.all_metrics = metrics_of([b for e in d["experience"] for b in e.get("bullets", [])] + [b for p in d["projects"] for b in p["bullets"]])
        self.summary_metrics = list(self.r.get("summary_metrics") or [])   # whole claims only (cause + number)
        self.stems = {_stem(w) for w in self.vocab}

    def entry_vocab(self, entry: dict[str, Any]) -> set[str]:
        return set(_words(" ".join(entry.get("bullets", []) + [entry.get("tech", ""), entry.get("title", ""), entry.get("name", "")])))


def _stem(w: str) -> str:
    """Crude stem so word forms match ("eliminating" = "eliminated" = "eliminate")."""
    for suf in ("ing", "ed", "es", "s", "e"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def _sq(s: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", str(s).lower())


def _key_words(s: str) -> set[str]:
    return {_stem(w) for w in _words(s) if w not in GENERIC and len(w) > 2}


def _best_source(text: str, orig: list[str], claimed: int | None) -> int | None:
    """The original bullet a rewording really comes from: the claimed one unless another shares clearly more of its words."""
    t = _key_words(text)
    if not t:
        return claimed
    score = [len(t & _key_words(o)) / len(t) for o in orig]
    best = max(range(len(orig)), key=lambda i: score[i]) if orig else None
    if best is None or score[best] < 0.3:
        return claimed
    if claimed is None or score[best] >= score[claimed] + 0.25:
        return best
    return claimed


def _role_short(role: str) -> str:
    return re.sub(r"\s*\([^)]*\)", "", role).strip()   # "Full Stack Developer (Python) (B.E. IT, 2026)" read badly and cost a line


def pick_role(asked: str, title: str, allowed: list[str], default: str) -> str:
    """The allowed headline role closest to the one asked for (then to the job title); never an unrelated one."""
    if asked in allowed:
        return asked
    for text in (asked, title):
        have = set(re.findall(r"[a-z]+", str(text or "").lower()))
        if not have:
            continue
        hits = [r for r in allowed if set(re.findall(r"[a-z]+", _role_short(r).lower())) <= have]
        if hits:
            return max(hits, key=len)
        fams = ((r"devops|\bsre\b|reliability|platform|infrastructure|mlops", "Site Reliability Engineer"), (r"full.?stack", "Full Stack Developer"),
                (r"back.?end", "Backend Engineer"), (r"\bllm|gen.?ai|generative", "Generative AI Engineer"), (r"\bai\b|agentic|prompt", "AI Engineer"),
                (r"machine learning|\bml\b", "Machine Learning Engineer"), (r"data scien", "Data Scientist"), (r"analyst", "Data Analyst"),
                (r"python", "Python Developer"), (r"developer|programmer", "Software Developer"), (r"engineer", "Software Engineer"))
        for rx, want in fams:
            if re.search(rx, str(text), re.I):
                hit = next((r for r in allowed if r == want), None) or next((r for r in allowed if r.startswith(want)), None)
                if hit:
                    return hit
    return default


def with_role(summary: str, role: str) -> str:
    """The summary's leading job title = the headline's role."""
    s = re.sub(r"^\s*(\*\*)?[^.;:*]{2,70}?(?:\*\*)?\s*(?=\(B\.E\.)", "", summary)
    return f"{_role_short(role)} {s}" if s != summary or s.startswith("(B.E.") else summary


def default_summary(d: dict[str, Any], role: str) -> str:
    """The owner's own summary for this kind of role (me.resume.summary_by_family, {role} = the headline role), else the master one."""
    r, low = d["resume"], role.lower()
    fam = ("sre" if "reliability" in low else "data" if low.startswith("data") else "ai" if re.search(r"\bai\b|\bml\b|machine", low)
           else "fullstack" if "full stack" in low else "software")
    text = (r.get("summary_by_family") or {}).get(fam)
    return _norm(text).replace("{role}", _role_short(role)) if text else with_role(_norm(r["default"]["summary"]), role)


def _salvage_summary(summary: str, f: "Facts") -> str:
    """The sentences of a refused summary that pass on their own, plus one locked claim; '' when the opening itself fails."""
    parts = [x.strip().rstrip(".") for x in re.split(r"\.\s+", summary.replace("B.E.", "B\x02E\x02")) if x.strip()]
    parts = [x.replace("\x02", ".") + "." for x in parts]
    if not parts or "(B.E." not in parts[0] or _text_problem(parts[0], f, None, f.summary_metrics, 330):
        return ""
    keep = [x for x in parts if not _text_problem(x, f, None, f.summary_metrics, 330)]
    if not any(re.search(r"\d", x.replace("(B.E. IT, 2026)", "")) for x in keep):
        for c in f.summary_metrics:
            if c.startswith("built ") and len(plain(" ".join(keep))) + len(c) < 255:
                keep.append(c[0].upper() + c[1:] + ".")
                break
    out = " ".join(keep)
    return out if len(plain(out)) >= 170 and not _text_problem(out, f, None, f.summary_metrics, 330) else ""


def _text_problem(text: str, f: Facts, own_vocab: set[str] | None, metrics: list[str], max_chars: int) -> str:
    """'' if the text says nothing beyond the facts; else why not."""
    t = _norm(text)
    if not t or t.count("**") % 2:
        return "empty or unbalanced **bold**"
    if len(plain(t)) > max_chars:
        return f"too long ({len(plain(t))} > {max_chars} characters)"
    bad = _numbers_ok(t, metrics)
    if bad:
        return f"number outside its locked phrase: {bad}"
    for w in _words(t):
        if w and w not in f.vocab and w not in GENERIC and w not in f.skills and _stem(w) not in f.stems:
            return f"word not in your file: '{w}'"
    if own_vocab is not None:   # bullets: tools / names only from the same role or project
        own_stems = {_stem(x) for x in own_vocab}
        toks = [x for w in _WORD.findall(plain(t)) for x in w.split("/") if x.strip(".,;:'")]
        for i, w in enumerate(toks):
            lw = (_words(w) or [""])[0]
            named = i > 0 and (any(c.isupper() for c in w) or bool(re.search(r"[0-9+#]", w))) and lw not in GENERIC
            if (named or lw in f.tools) and lw not in own_vocab and _stem(lw) not in own_stems:
                return f"'{w}' is not part of this bullet's facts"
    if re.search(r"[.!?]\s+[a-z]", plain(t)):
        return "a sentence starts in lower case"
    return ""


# ---------------------------------------------------------------- params -> clean resume data

def defaults(d: dict[str, Any] | None = None) -> dict[str, Any]:
    """The default (master) resume as params."""
    d = d or me_file.load()
    r = d["resume"]["default"]
    return {"role": r["role"], "terms": r["terms"], "summary": r["summary"],
            "skills": [{"label": x["label"], "items": x["items"]} for x in d["skills"]["rows"]],
            "experience": {e["id"]: [{"from": i, "text": b} for i, b in enumerate(e["bullets"])] for e in d["experience"] if e.get("id")},
            "projects": [{"id": p["id"], "bullets": [{"from": i, "text": b} for i, b in enumerate(p["bullets"])]} for p in d["projects"]],
            "achievements": [a["id"] for a in d["achievements"]]}


def clean(params: dict[str, Any], d: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Params checked against the facts. Returns (resume data for the template, warnings)."""
    d = d or me_file.load()
    f = Facts(d)
    base = defaults(d)
    lim = f.r.get("limits", {})
    warn: list[str] = []
    p = {**base, **{k: v for k, v in (params or {}).items() if v not in (None, "", [], {})}}

    role = pick_role(str(p["role"]), str(p.get("job_title") or ""), f.r["roles_allowed"], base["role"])
    jd = _sq(f"{p.get('job_title') or ''} {p['jd']}") if p.get("jd") else ""

    def asked(item: str) -> bool:   # a `near` skill is shown only when the job really names it
        return not jd or item.lower() in f.have or _sq(item) in jd

    if p["role"] != role:
        warn.append(f"role '{p['role']}' is not in roles_allowed; kept '{role}'")
    lo, hi = lim.get("headline_terms", [3, 6])
    terms = [f.skills[t.lower()] for t in p["terms"] if isinstance(t, str) and t.lower() in f.skills]
    warn += [f"headline term '{t}' is not one of your skills (dropped)" for t in p["terms"] if isinstance(t, str) and t.lower() not in f.skills]
    terms = [t for t in dict.fromkeys(terms) if asked(t) or t in base["terms"]][:hi]
    if len(terms) < lo:   # top up from the skills the params put first (the job's most relevant), else the defaults
        firsts = [str(i) for r in (p["skills"] if isinstance(p["skills"], list) else []) if isinstance(r, dict) for i in (r.get("items") or [])[:2]]
        for t in firsts + base["terms"]:
            if len(terms) >= lo:
                break
            if t.lower() in f.skills and asked(t) and f.skills[t.lower()] not in terms:
                terms.append(f.skills[t.lower()])

    summary = _norm(p["summary"])
    if summary != _norm(base["summary"]):
        summary = with_role(summary, role)
    why = _text_problem(summary, f, None, f.summary_metrics, 330) if summary != _norm(base["summary"]) else ""
    if why:
        saved = _salvage_summary(summary, f)
        warn.append(f"summary refused ({why}); " + ("its checked sentences kept" if saved else "default summary used"))
        summary = saved or default_summary(d, role)
    elif summary == _norm(base["summary"]) and role != base["role"]:
        summary = default_summary(d, role)
    if role != base["role"] or summary != _norm(base["summary"]):
        summary = with_role(summary, role)

    rows_in = {str(r.get("label")): r for r in p["skills"] if isinstance(r, dict)}
    lo, hi = lim.get("skill_items_per_row", [3, 12])
    skills = []
    order = [lbl for lbl in rows_in if lbl in f.rows] + [lbl for lbl in f.rows if lbl not in rows_in]
    default_rows = {r["label"]: r["items"] for r in d["skills"]["rows"]}
    home = {i: r["label"] for r in d["skills"]["rows"] for i in r["items"]}   # each skill is shown once, in its own row
    shown: set[str] = set()
    for lbl in order:
        got = rows_in.get(lbl, {}).get("items") or default_rows[lbl]
        items = []
        for it in got:
            k = str(it).lower()
            if k in f.skills:
                if asked(f.skills[k]) and home.get(f.skills[k], lbl) == lbl and f.skills[k] not in shown:
                    items.append(f.skills[k])
            else:
                warn.append(f"skill '{it}' is not in your file or near list (dropped)")
        # Your own skills are never dropped (they are ATS keywords): the chosen order first, then the rest of the row. The one-line
        # rule (_fit) trims from the END, i.e. the least relevant, only when the row is too long.
        items = list(dict.fromkeys(items + [i for i in default_rows[lbl] if i not in items]))[:hi]
        items = items if len(items) >= lo else default_rows[lbl]
        shown |= set(items)
        skills.append({"label": lbl, "items": items})

    def bullets(entry: dict[str, Any], given: Any, rng: list[int], key: str) -> list[dict[str, Any]]:
        orig = entry["bullets"]
        out: list[dict[str, Any]] = []
        for g in (given if isinstance(given, list) else []):
            g = {"text": g} if isinstance(g, str) else g
            src = g.get("from") if isinstance(g.get("from"), int) and 0 <= g.get("from") < len(orig) else None
            text = _norm(g.get("text") or (orig[src] if src is not None else ""))
            if src is not None and plain(text) == plain(orig[src]):
                out.append({"text": text, "from": src})
                continue
            src = _best_source(text, orig, src)
            why = _text_problem(text, f, set(_words(orig[src])), metrics_of([orig[src]]), 135) if src is not None else "matches no original bullet"
            if why:
                if src is not None:
                    warn.append(f"{key} bullet {src}: rewrite refused ({why}); original kept")
                    out.append({"text": orig[src], "from": src})
                else:
                    warn.append(f"{key}: new bullet refused ({why})")
                continue
            out.append({"text": text, "from": src})
        out = [b for i, b in enumerate(out) if b["from"] is None or b["from"] not in [x["from"] for x in out[:i]]]
        if len(out) < rng[0]:
            used = {b["from"] for b in out}
            out += [{"text": b, "from": i} for i, b in enumerate(orig) if i not in used][: rng[0] - len(out)]
        return out[: rng[1]]

    experience = []
    for e in d["experience"]:
        if not e.get("id"):
            continue
        experience.append({"id": e["id"], "employer": e.get("resume_employer") or e["employer"], "href": e.get("employer_href", ""),
                           "title": e["title"], "dates": e.get("dates", ""),
                           "bullets": bullets(e, p["experience"].get(e["id"]) if isinstance(p["experience"], dict) else None,
                                              lim.get("experience_bullets", [2, 4]), e["id"])})

    lo, hi = lim.get("projects", [2, 4])
    projects = []
    for pr in p["projects"]:
        pid = pr.get("id") if isinstance(pr, dict) else pr
        if pid not in f.projects or any(x["id"] == pid for x in projects):
            if pid not in f.projects:
                warn.append(f"project '{pid}' is not in your file (dropped)")
            continue
        src = f.projects[pid]
        given = pr.get("bullets") if isinstance(pr, dict) else None
        projects.append({"id": pid, "name": src["name"], "href": src.get("href", ""), "tech": src["tech"], "dates": src["dates"],
                         "bullets": bullets(src, given if given else [{"from": i} for i in range(len(src["bullets"]))],
                                            lim.get("project_bullets", [1, 3]), pid)})
    for pid in f.projects:
        if len(projects) >= lo:
            break
        if not any(x["id"] == pid for x in projects):
            src = f.projects[pid]
            projects.append({"id": pid, "name": src["name"], "href": src.get("href", ""), "tech": src["tech"], "dates": src["dates"],
                             "bullets": bullets(src, [{"from": i} for i in range(len(src["bullets"]))], lim.get("project_bullets", [1, 3]), pid)})
    projects = projects[:hi]

    lo, hi = lim.get("achievements", [2, 4])
    ach = [a for a in dict.fromkeys(p["achievements"]) if a in f.achievements][:hi]
    if len(ach) < lo:
        ach = (ach + [a for a in f.achievements if a not in ach])[:lo]

    data = {"name": f.r["name"], "contact": f.r["contact"], "role": role, "terms": terms, "tail": f.r.get("headline_tail", ""),
            "summary": summary, "skills": skills, "experience": experience, "projects": projects,
            "achievements": [f.achievements[a] for a in ach], "education": f.r["education_lines"],
            "_defaults": {"summary": default_summary(d, role) if role != base["role"] else _norm(base["summary"]), "orig": {**{e["id"]: e["bullets"] for e in d["experience"] if e.get("id")},
                                                                      **{k: v["bullets"] for k, v in f.projects.items()}}}}
    return data, warn


# ---------------------------------------------------------------- template

_LINK_SVG = ('<svg class="lnk" viewBox="0 0 12 12" fill="none" stroke="#333" stroke-width="1.1"><path d="M7 1.5h3.5V5"/>'
             '<path d="M10.5 1.5 5.5 6.5"/><path d="M9 7.5V10.5H1.5V3H4.5"/></svg>')


def _font_css() -> str:
    out = []
    for fname, weight, style in (("SourceSans3-Regular.ttf", 400, "normal"), ("SourceSans3-It.ttf", 400, "italic"),
                                 ("SourceSans3-Bold.ttf", 700, "normal"), ("SourceSans3-BoldIt.ttf", 700, "italic")):
        fp = TEMPLATE_DIR / "fonts" / fname
        if fp.exists():
            b64 = base64.b64encode(fp.read_bytes()).decode()
            out.append(f"@font-face{{font-family:'Source Sans 3';src:url(data:font/ttf;base64,{b64}) format('truetype');font-weight:{weight};font-style:{style};}}")
    return "\n".join(out)


_FONTS: list[str] = []


def render_html(data: dict[str, Any]) -> str:
    if not _FONTS:
        _FONTS.append(_font_css())
    e = html.escape
    head = " | ".join(x for x in (data["role"], " • ".join(data["terms"]), data["tail"]) if x)
    contact = '<span class="sep">|</span>'.join(f'<a href="{e(c["href"])}">{e(c["text"])}</a>' for c in data["contact"])
    skills = "".join(f'<div data-check="skill:{i}"><b>{e(r["label"])}:</b> {e(", ".join(r["items"]))}</div>' for i, r in enumerate(data["skills"]))

    orig = data.get("_defaults", {}).get("orig", {})

    def lis(key: str, bl: list[dict[str, Any]]) -> str:
        mets = metrics_of(orig.get(key, []))
        return "<ul>" + "".join(f'<li data-check="b:{key}:{i}">{_bold_html(b["text"], mets)}</li>' for i, b in enumerate(bl)) + "</ul>"

    exp, groups = [], []
    for x in data["experience"]:   # consecutive roles at the same employer share one block (nested, like FlowCV)
        if groups and groups[-1][0]["employer"] == x["employer"]:
            groups[-1].append(x)
        else:
            groups.append([x])
    for g in groups:
        emp = e(g[0]["employer"])
        emp_html = f'<a href="{e(g[0]["href"])}">{emp}{_LINK_SVG}</a>' if g[0].get("href") else emp
        if len(g) == 1:
            x = g[0]
            exp.append(f'<div class="ent single"><div class="row"><span><b>{e(x["title"])},</b> {emp_html}</span><span class="d">{e(x["dates"])}</span></div>{lis(x["id"], x["bullets"])}</div>')
        else:
            roles = "".join(f'<div class="role"><div class="row"><b>{e(x["title"])}</b><span class="d">{e(x["dates"])}</span></div>{lis(x["id"], x["bullets"])}</div>' for x in g)
            exp.append(f'<div class="ent"><div class="emp"><b>{emp_html}</b></div><div class="nest">{roles}</div></div>')
    projects = "".join(
        f'<div class="ent single"><div class="row"><span><a href="{e(p["href"])}"><b>{e(p["name"])}</b>{_LINK_SVG}</a>, Tech: {e(p["tech"])}</span>'
        f'<span class="d">{e(p["dates"])}</span></div>{lis(p["id"], p["bullets"])}</div>' for p in data["projects"])
    ach = "".join(f'<div>{_bold_html(a["text"])}' + (f' <a class="pl" href="{e(a["href"])}">{e(a["link_text"])}</a>{_LINK_SVG}' if a.get("href") else "") + "</div>"
                  for a in data["achievements"])
    edu = "".join(f'<div class="row"><span><b>{e(x["lead"])}</b> {e(x["rest"])}</span><span class="d">{e(x["year"])}</span></div>' for x in data["education"])
    t = (TEMPLATE_DIR / "template.html").read_text(encoding="utf-8")
    for k, v in {"FONT_CSS": _FONTS[0], "TITLE": e(data["name"]) + " Resume", "NAME": e(data["name"]), "HEADLINE": e(head),
                 "CONTACT": contact, "SUMMARY": _bold_html(data["summary"]), "SKILLS": skills, "EXPERIENCE": "".join(exp),
                 "PROJECTS": projects, "ACHIEVEMENTS": ach, "EDUCATION": edu}.items():
        t = t.replace("{{" + k + "}}", v)
    return t


_MEASURE = """() => {
  const out = {};
  for (const el of document.querySelectorAll('[data-check]')) {
    const lh = parseFloat(getComputedStyle(el).lineHeight) || 14;
    const k = el.getAttribute('data-check');
    out[k] = k === 'headline' ? (el.scrollWidth > el.clientWidth + 1 ? 2 : 1) : Math.round(el.getBoundingClientRect().height / lh);
  }
  return {lines: out, height: document.body.getBoundingClientRect().height};
}"""


def _fit(data: dict[str, Any], page, warn: list[str]) -> dict[str, Any]:
    """Render, measure, fix overflows (max 12 rounds). Returns the data that fits."""
    orig = data["_defaults"]["orig"]
    for _ in range(12):
        page.set_content(render_html(data), wait_until="load")
        m = page.evaluate(_MEASURE)
        lines, changed = m["lines"], False
        if lines.get("headline", 1) > 1 and len(data["terms"]) > 3:
            data["terms"] = data["terms"][:-1]
            warn.append("headline too long: dropped a term")
            changed = True
        if lines.get("summary", 2) > 2 and data["summary"] != data["_defaults"]["summary"]:
            data["summary"] = data["_defaults"]["summary"]
            warn.append("summary over 2 lines: default summary used")
            changed = True
        elif lines.get("summary", 2) > 2 and ";" in data["summary"]:   # the default itself is too long with this role: drop its last claim
            data["summary"] = data["_defaults"]["summary"] = data["summary"].rsplit(";", 1)[0].rstrip() + "."
            changed = True
        for k, n in lines.items():
            if k.startswith("skill:") and n > 1:
                row = data["skills"][int(k[6:])]
                if len(row["items"]) > 3:
                    row["items"] = row["items"][:-1]
                    changed = True
            if k.startswith("b:") and n > 1:
                _, key, i = k.split(":")
                blist = next((x["bullets"] for x in data["experience"] + data["projects"] if x["id"] == key), None)
                b = blist[int(i)] if blist else None
                if b and b.get("from") is not None and plain(b["text"]) != plain(orig[key][b["from"]]):
                    warn.append(f"{key} bullet {b['from']}: over one line, original kept")
                    b["text"] = orig[key][b["from"]]
                    changed = True
        if changed:
            continue
        if m["height"] <= A4_HEIGHT_PX:
            return data
        # over one page: shed the least important content first
        if len(data["achievements"]) > 2:
            data["achievements"] = data["achievements"][:-1]
        elif any(len(p["bullets"]) > 1 for p in data["projects"]):
            p = max(reversed(data["projects"]), key=lambda x: len(x["bullets"]))
            p["bullets"] = p["bullets"][:-1]
        elif len(data["projects"]) > 2:
            data["projects"] = data["projects"][:-1]
        else:
            warn.append("still over one page")
            return data
        warn.append("over one page: removed some lower-ranked content")
    return data


def _grow(data: dict[str, Any], page, lim: dict[str, Any], full: dict[str, Any]) -> dict[str, Any]:
    """Room left at the bottom (> 60 px): put back the owner's own bullets (then projects, achievements) while the page still fits."""
    def height(x: dict[str, Any]) -> float:
        page.set_content(render_html(x), wait_until="load")
        return page.evaluate(_MEASURE)["height"]

    tries: list[tuple[str, str, int]] = []
    for part, key in (("experience", "experience_bullets"), ("projects", "project_bullets")):
        for x in data[part]:
            orig = data["_defaults"]["orig"][x["id"]]
            used = {b["from"] for b in x["bullets"]}
            tries += [(part, x["id"], i) for i in range(len(orig)) if i not in used][: max(0, lim.get(key, [1, 3])[1] - len(x["bullets"]))]
    tries += [("project+", p["id"], 0) for p in full["projects"] if p["id"] not in {x["id"] for x in data["projects"]}]
    tries += [("achievement+", a["id"], 0) for a in full["achievements"] if a["id"] not in {x["id"] for x in data["achievements"]}]
    if height(data) > A4_HEIGHT_PX - 60:
        return data
    for part, key, i in tries:
        if part == "project+" and len(data["projects"]) >= lim.get("projects", [2, 4])[1]:
            continue
        new = copy.deepcopy(data)
        if part == "project+":
            new["projects"].append(copy.deepcopy(next(p for p in full["projects"] if p["id"] == key)))
        elif part == "achievement+":
            new["achievements"].append(next(a for a in full["achievements"] if a["id"] == key))
        else:
            ent = next(x for x in new[part] if x["id"] == key)
            ent["bullets"].append({"text": data["_defaults"]["orig"][key][i], "from": i})
        if height(new) <= A4_HEIGHT_PX - 24:   # keep a bottom margin
            data = new
    return data


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(s or "")).strip("_")[:40]


def build(params: dict[str, Any] | None = None, out: Path | None = None) -> dict[str, Any]:
    """params -> PDF on disk. Returns {"path", "file_name", "warnings", "pages", "data"}."""
    from playwright.sync_api import sync_playwright
    from pypdf import PdfReader

    from fresherpilot.core import users

    params = params or {}
    d = me_file.load()
    data, warn = clean(params, d)
    full = clean({}, d)[0]
    params = {k: v for k, v in params.items() if k != "jd"}
    if out is None:
        folder = users.path("resumes")
        folder.mkdir(exist_ok=True)
        name = "_".join(x for x in (_safe(params.get("company")), _safe(params.get("job_title") or data["role"]), time.strftime("%Y%m%d-%H%M%S")) if x)
        out = folder / f"{name}.pdf"
    with PW_LOCK, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 794, "height": 1123})
            data = _grow(_fit(data, page, warn), page, d["resume"].get("limits", {}), full)
            page.set_content(render_html(data), wait_until="load")
            out.write_bytes(page.pdf(format="A4", print_background=True, prefer_css_page_size=True))
        finally:
            browser.close()
    pages = len(PdfReader(str(out)).pages)
    info = {"path": str(out), "file_name": d.get("resume_file") or "Resume.pdf", "warnings": warn, "pages": pages,
            "params": params, "data": {k: v for k, v in data.items() if k != "_defaults"}}
    out.with_suffix(".json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info
