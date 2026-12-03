"""Tests for the tailored-resume system (me.json + fixed template + guard rails). No AI calls.

python -m tests.test_resume_builder          # guards + rendering (~20 s, headless Chromium)
python -m tests.test_resume_builder --live   # + the running app's endpoints (http://localhost:8000)

1. guard rails on content: locked numbers, own-entry tools, file-only words, skills/near skills, summary claims
2. params cleaning: unknown roles/skills/projects dropped, minimum counts topped up, order respected
3. rendering: default resume = 1 page, same sections as the FlowCV original, overflowing bullets reverted, rows trimmed
4. central file: profile loads from me.json, the mirror matches, a profile save keeps resume bullets
5. (--live) endpoints: build from params, file served, upload endpoint falls back to the master when the switch is off
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAILS.append(name)


def t_guards() -> None:
    from fresherpilot.apply import me
    from fresherpilot.apply import resume_builder as rb

    d = me.load()
    f = rb.Facts(d)
    e1a = next(e for e in d["experience"] if e["id"] == "e1a")
    own, mets = f.entry_vocab(e1a), rb.metrics_of(e1a["bullets"])
    p = lambda t: rb._text_problem(t, f, own, mets, 135)  # noqa: E731
    check("bullet: original wording passes", p(rb._norm(e1a["bullets"][2])), "")
    check("bullet: reworded, metric copied exactly passes",
          p("Automated **ML model migration** from ~1 hour per model to ~5 seconds for multiple models."), "")
    check("bullet: metric moved to other words refused ('per model')",
          bool(p("Cut ML model migration from ~1 hour to ~5 seconds per model via automation.")), True)
    check("bullet: invented number refused", bool(p("Automated incident handling for 50+ services with an AI agent.")), True)
    check("bullet: tool from another project refused (Qdrant is not in this role)",
          bool(p("Automated incident handling with an internal AI agent using Qdrant.")), True)
    check("bullet: word not in the file refused", bool(p("Spearheaded incident handling with an internal AI agent.")), True)
    check("bullet: word form of a file word passes (eliminating ~ eliminated)",
          p("Eliminating manual notebook and Excel tracking by building an OT operations dashboard."), "")
    check("bullet: unbalanced bold refused", bool(p("Automated **incident handling with an internal AI agent.")), True)
    check("bullet: lower-case sentence start refused", bool(p("Automated incident handling. built an OT operations dashboard.")), True)
    s = lambda t: rb._text_problem(t, f, None, f.summary_metrics, 330)  # noqa: E731
    check("summary: whole claim with its cause passes",
          s("Python Developer (B.E. IT, 2026) building FastAPI backends. Cut query latency from 73.7s to 79ms with a semantic intent router."), "")
    check("summary: bare metric attached to another cause refused",
          bool(s("AI Engineer (B.E. IT, 2026). Optimized vector search to cut latency from 73.7s to 79ms.")), True)
    check("summary: near skill may be named (LangChain)", s("AI Engineer (B.E. IT, 2026) building RAG apps with LangChain and LangGraph."), "")
    check("summary: self-praise word not in the file refused", bool(s("AI Engineer (B.E. IT, 2026), an expert in RAG.")), True)
    check("near: LangChain allowed (you have LangGraph)", "langchain" in f.skills, True)
    check("near: Kubernetes not allowed", "kubernetes" in f.skills, False)
    check("near: Java not allowed", "java" in f.skills, False)


def t_clean() -> None:
    from fresherpilot.apply import me
    from fresherpilot.apply import resume_builder as rb

    d = me.load()
    data, warn = rb.clean({}, d)
    check("defaults: every role, up to 4 projects, 4 achievements", (len(data["experience"]), len(data["projects"]), len(data["achievements"])), (3, 4, 4))
    check("defaults: no warnings", warn, [])
    data, warn = rb.clean({"role": "Rocket Scientist", "terms": ["Python", "Kubernetes", "LangChain", "RAG", "Java"],
                           "skills": [{"label": "Machine Learning", "items": ["PyTorch", "TensorFlow", "Spark", "Keras"]}],
                           "projects": [{"id": "p3"}, {"id": "p9"}, {"id": "p1"}], "achievements": ["a3", "zz"]}, d)
    check("role not allowed -> default kept", data["role"], d["resume"]["default"]["role"])
    check("terms: unknown dropped, near kept, topped up to 4", data["terms"], ["Python", "LangChain", "RAG", "PyTorch"])
    ml = next(r for r in data["skills"] if r["label"] == "Machine Learning")
    check("skills: row given first is shown first", data["skills"][0]["label"], "Machine Learning")
    check("skills: chosen order first, near TensorFlow kept, Spark dropped", ml["items"][:3], ["PyTorch", "TensorFlow", "Keras"])
    ml_file = next(r for r in d["skills"]["rows"] if r["label"] == "Machine Learning")
    check("skills: your own skills are never dropped", set(ml_file["items"]) <= set(ml["items"]), True)
    lo = d["resume"]["limits"]["projects"][0]
    check("projects: order kept, unknown dropped, topped up to the minimum", [p["id"] for p in data["projects"]][:2] == ["p3", "p1"] and len(data["projects"]) == max(2, lo), True)
    check("achievements: topped up to the minimum 2", len(data["achievements"]), 2)
    check("warnings mention the dropped items", all(any(x in w for w in warn) for x in ("Kubernetes", "Spark", "p9", "Rocket")), True)
    data, warn = rb.clean({"experience": {"e1a": [{"from": 2, "text": "Cut ML model migration from ~1 hour to ~5 seconds per model."},
                                                  {"from": 0}]}}, d)
    e1a = next(e for e in data["experience"] if e["id"] == "e1a")
    check("experience: refused rewrite -> original bullet, order kept",
          [rb.plain(b["text"])[:22] for b in e1a["bullets"]], ["Cut ML model migration", "Automated incident han"])
    data, _ = rb.clean({"experience": {"e1a": [{"from": 1}]}}, d)
    check("experience: below the minimum 2 bullets -> topped up", len(next(e for e in data["experience"] if e["id"] == "e1a")["bullets"]), 2)


def t_dec3() -> None:
    """Dec 3 audit of 241 tailored resumes: one check per bug found."""
    from fresherpilot.apply import me, tailor
    from fresherpilot.apply import resume_builder as rb

    d = me.load()
    lines = lambda key, given: next(x for x in rb.clean({"experience": {key: given}}, d)[0]["experience"] if x["id"] == key)["bullets"]  # noqa: E731
    got = lines("e1b", [{"from": 0, "text": "Cut structured query latency by 99.89% (73.7s to 79ms) with a semantic intent router on FastAPI."}])
    check("tool of a sibling bullet refused", "FastAPI" in got[0]["text"], False)
    got = lines("e1b", [{"from": 0, "text": "Cut structured query latency by 99.89% (73.7s to 79ms) with a semantic intent router using qdrant."}])
    check("the same in lower case refused", "qdrant" in got[0]["text"], False)
    pr = next(x for x in rb.clean({"projects": [{"id": "p1", "bullets": [{"from": 0}, {"from": 1, "text": "Implemented cosine similarity on Qdrant embeddings to score resume-JD fit."}]}]}, d)[0]["projects"] if x["id"] == "p1")
    check("a fact is never printed twice (wrong bullet number)", sum("cosine" in rb.plain(b["text"]) for b in pr["bullets"]), 1)
    data, _ = rb.clean({"role": "DevOps Engineer", "job_title": "DevOps Engineer", "summary": "DevOps Engineer (B.E. IT, 2026) building **Python/FastAPI** backends on AWS/Azure."}, d)
    check("headline role = summary role", rb.plain(data["summary"]).startswith(rb._role_short(data["role"])), True)
    check("unlisted role -> the nearest allowed one", data["role"], "Site Reliability Engineer (ML)")
    for r in d["resume"]["roles_allowed"]:
        s = rb.plain(rb.clean({"role": r}, d)[0]["summary"])
        check(f"default summary starts with {r}", s.replace("AI/ML", "AI / ML").startswith(rb._role_short(r)) and ") (" not in s, True)
    data, _ = rb.clean({"skills": [{"label": "Languages & Core CS", "items": ["Python", "Git", "SQL"]}]}, d)
    check("a skill appears once", sum("Git" in r["items"] for r in data["skills"]), 1)
    sk = {"skills": [{"label": "Vector Search & Retrieval", "items": ["Qdrant", "Semantic Search", "Embeddings"]}]}
    shown = lambda jd: any("Semantic Search" in r["items"] for r in rb.clean({**sk, "jd": jd}, d)[0]["skills"])  # noqa: E731
    check("near skill only when the job names it", (shown("Perl and Oracle scripting"), shown("Build semantic search")), (False, True))
    check("headline has at least 4 skills", len(rb.clean({"terms": ["Python"]}, d)[0]["terms"]) >= 4, True)
    data, _ = rb.clean({"terms": ["React.js", "Python"], "summary": "Full Stack Developer (B.E. IT, 2026) building React.js apps with TypeScript.",
                        "skills": [{"label": "Languages & Core CS", "items": ["Python", "React.js", "TypeScript"]}]}, d)
    import re
    check("form-only skills never reach the resume", re.search("React|TypeScript|Tailwind|Bootstrap", json.dumps({k: v for k, v in data.items() if k != "_defaults"})), None)
    check("missing list leaves out what you have", tailor._really_missing(d, ["Prompt engineering", "Large Language Models (LLMs)", "React", "Perl"]), ["Perl"])


def t_render() -> None:
    import fitz

    from fresherpilot.apply import resume_builder as rb
    from fresherpilot.core import users

    tmp = Path(tempfile.mkdtemp())
    info = rb.build({}, out=tmp / "default.pdf")
    check("default: one page", info["pages"], 1)
    check("default: no warnings", info["warnings"], [])
    page = fitz.open(str(tmp / "default.pdf"))[0]
    text = page.get_text()
    for sec in ("PROFILE", "SKILLS", "PROFESSIONAL EXPERIENCE", "TECHNICAL PROJECTS", "TECHNICAL ACHIEVEMENTS", "EDUCATION"):
        check(f"default: section {sec}", sec in text, True)
    fonts = {s["font"] for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]}
    check("default: Source Sans font embedded", any("SourceSans" in x for x in fonts), True)
    orig = fitz.open(str(users.path("Rugved_Rajesh_Chandekar_Resume.pdf")))[0]

    def ys(pg):
        return [round(ln["bbox"][1]) for b in pg.get_text("dict")["blocks"] for ln in b.get("lines", [])
                if "".join(s["text"] for s in ln["spans"]).strip() in ("PROFILE", "SKILLS", "PROFESSIONAL EXPERIENCE", "TECHNICAL PROJECTS", "TECHNICAL ACHIEVEMENTS", "EDUCATION")]
    a, b = ys(page), ys(orig)
    # the header block (name, headline, contact, PROFILE, SKILLS) must sit where FlowCV puts it; later sections move with your content
    check("layout: header + first sections within 10 pt of the FlowCV original", len(a) == len(b) == 6 and all(abs(x - y) <= 10 for x, y in zip(a[:2], b[:2])), True)
    long_text = "Automated incident handling with an internal AI agent for a production ML forecasting platform " * 2
    info = rb.build({"experience": {"e1a": [{"from": 0, "text": long_text.strip() + "."}, {"from": 1}]}}, out=tmp / "long.pdf")
    check("overflow: a 2-line bullet is not on the page", "platform Automated" not in fitz.open(str(tmp / "long.pdf"))[0].get_text().replace("\n", " "), True)
    check("overflow: one page", info["pages"], 1)
    info = rb.build({"role": "Site Reliability Engineer (ML)", "experience": {"e1a": [{"from": 0}]}, "projects": [{"id": "p1", "bullets": [{"from": 0}]}], "achievements": ["a1"]}, out=tmp / "sre.pdf")
    pg = fitz.open(str(tmp / "sre.pdf"))[0]
    check("summary: 2 lines with a long role", len([x for x in pg.get_text().split("SKILLS")[0].split("PROFILE")[-1].split("\n") if x.strip()]), 2)
    check("no large empty bottom", pg.rect.height - max(b[3] for b in pg.get_text("blocks")) < 140, True)
    many = ["Python", "SQL", "MySQL", "SQLite", "Data Structures & Algorithms", "OOP", "Object-Oriented Programming", "PostgreSQL",
            "Pandas", "NumPy", "Jupyter Notebook", "Matplotlib"]
    info = rb.build({"skills": [{"label": "Languages & Core CS", "items": many}]}, out=tmp / "row.pdf")
    row = next(r for r in info["data"]["skills"] if r["label"] == "Languages & Core CS")
    check("long skill row trimmed to one line", 3 <= len(row["items"]) < len(many), True)
    check("long skill row: one page", info["pages"], 1)


def t_central_file() -> None:
    from fresherpilot.apply import applicant, me
    from fresherpilot.core import users

    d = me.load()
    prof = applicant.load_profile()
    check("profile comes from me.json (email)", prof["personal"]["email"], d["personal"]["email"])
    check("profile has projects + skills for the form filler", ("projects" in prof, "skills" in prof), (True, True))
    mirror = json.loads(users.path("applicant_profile.json").read_text(encoding="utf-8"))
    check("mirror = me.json profile sections", all(mirror.get(k) == d.get(k) for k in me.PROFILE_KEYS), True)
    # a save from the profile editor (which knows nothing about bullets) must keep them; done on a copy, then restored
    before = me.path().read_text(encoding="utf-8"), users.path("applicant_profile.json").read_text(encoding="utf-8")
    try:
        edited = copy.deepcopy(prof)
        for e in edited["experience"]:
            e.pop("bullets", None)
            e.pop("id", None)
        edited["job_preferences"]["notice_period"] = "TEST-VALUE"
        applicant.save_profile(edited)
        after = me.load()
        check("profile save: value lands in me.json", after["job_preferences"]["notice_period"], "TEST-VALUE")
        check("profile save: resume bullets kept", [len(e.get("bullets", [])) for e in after["experience"]], [len(e["bullets"]) for e in d["experience"]])
    finally:
        me.path().write_text(before[0], encoding="utf-8")
        users.path("applicant_profile.json").write_text(before[1], encoding="utf-8")


def t_live() -> None:
    import requests

    base = "http://localhost:8000"
    r = requests.post(base + "/api/resume/build", json={"company": "Test Co", "job_title": "Test Role", "role": "Python Developer",
                                                         "terms": ["Python", "FastAPI", "Kubernetes"]}, timeout=120).json()
    check("live build: one page", r.get("pages"), 1)
    check("live build: Kubernetes refused", any("Kubernetes" in w for w in r.get("warnings", [])), True)
    f = requests.get(base + r["url"], timeout=30)
    check("live build: file served as PDF", (f.status_code, f.content[:4]), (200, b"%PDF"))
    Path(r["path"]).unlink(missing_ok=True)
    Path(r["path"]).with_suffix(".json").unlink(missing_ok=True)
    on = requests.get(base + "/api/resume/tailor", timeout=30).json()["on"]
    if not on:
        m = requests.get(base + "/api/resume", params={"uid": "LinkedIn:0"}, timeout=30)
        master = requests.get(base + "/api/resume", timeout=30)
        check("switch off: upload = master resume", m.content == master.content, True)
    bad = requests.get(base + "/api/resume/file", params={"name": "../me.json"}, timeout=30)
    check("file endpoint refuses paths outside resumes/", bad.status_code, 404)


if __name__ == "__main__":
    t_guards()
    t_clean()
    t_dec3()
    t_central_file()
    t_render()
    if "--live" in sys.argv:
        t_live()
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)
