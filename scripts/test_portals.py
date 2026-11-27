"""Run the company-site apply agent (github_reader/applybot `Run`) against local MOCK portals (tests/mock_portals) and check what it submitted.

    python -m scripts.test_portals                 # every scenario
    python -m scripts.test_portals wd college_other native   # chosen ones
    python -m scripts.test_portals --show          # visible browser

Nothing leaves the machine except the AI calls (local keys). Checks are on MEANING (the value the portal received for a semantic key), never on ids."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "github_reader"))


def profile_and_resume() -> tuple[dict, str, Path]:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    ud = Path(next(iter(glob.glob(str(ROOT / "users" / "*" / "applicant_profile.json"))))).parent
    prof = json.loads((ud / "applicant_profile.json").read_text(encoding="utf-8"))
    resume = next(iter(sorted(glob.glob(str(ud / "*Resume.pdf")))), "")
    try:
        from pypdf import PdfReader
        prof["resume_text"] = "\n".join(pg.extract_text() or "" for pg in PdfReader(resume).pages)[:5000]
    except Exception:  # noqa: BLE001
        pass
    return prof, resume, ud


def eq(a, b) -> bool:
    return re.sub(r"\W+", " ", str(a or "")).strip().lower() == re.sub(r"\W+", " ", str(b or "")).strip().lower()


def has(a, b) -> bool:
    return re.sub(r"\W+", " ", str(b or "")).strip().lower() in re.sub(r"\W+", " ", str(a or "")).strip().lower()


SCHOOL_OK = {"exact": ["Government Engineering College, Chhatrapati Sambhajinagar"], "alias": ["Government Engineering College, Aurangabad"], "other": ["Other", "Other - India"]}


def scenarios(p: dict) -> dict[str, dict]:
    pe, jp, dv = p["personal"], p["job_preferences"], p["diversity"]

    def school(var):
        return lambda r: r.get("school") in SCHOOL_OK[var] or (var != "exact" and r.get("school") in SCHOOL_OK["other"])

    wd_checks = {
        "first name": lambda r: eq(r.get("first_name"), pe["first_name"]), "last name": lambda r: eq(r.get("last_name"), pe["last_name"]),
        "email": lambda r: eq(r.get("email"), pe["email"]), "phone digits": lambda r: re.sub(r"\D", "", str(pe["phone"]))[-10:] in re.sub(r"\D", "", str(r.get("phone"))),
        "country India": lambda r: r.get("country") == "India", "state": lambda r: eq(r.get("state"), pe["state"]), "city": lambda r: eq(r.get("city"), pe["city"]),
        "source": lambda r: bool(r.get("source")), "degree": lambda r: "bachelor" in str(r.get("degree")).lower(), "field": lambda r: bool(r.get("field")),
        "resume": lambda r: bool(r.get("resume")), "work 1 company": lambda r: bool(r.get("w0_company")), "work 1 from": lambda r: bool(r.get("w0_from")),
        "authorized yes": lambda r: r.get("authorized") == "Yes", "sponsorship no": lambda r: r.get("sponsorship") == "No", "prior no": lambda r: r.get("prior") == "No",
        "gender": lambda r: r.get("gender") == "Male", "veteran": lambda r: "not a protected" in str(r.get("veteran")).lower(), "disability no": lambda r: str(r.get("disability")).startswith("No"),
        "terms": lambda r: r.get("terms") is True, "name signature": lambda r: bool(r.get("sig_name")), "date": lambda r: bool(r.get("sig_date")),
    }
    out = {
        "wd": {"url": "/wd?college=exact", "site": "wd", "checks": {**wd_checks, "school exact": school("exact")}},
        "wd_alias": {"url": "/wd?college=alias", "site": "wd", "checks": {**wd_checks, "school alias": school("alias")}},
        "wd_other": {"url": "/wd?college=other", "site": "wd", "checks": {**wd_checks, "school other": school("other")}},
        "wd_v2": {"url": "/wd?college=other&v=2", "site": "wd", "checks": {**wd_checks, "school other": school("other")}},
        "native": {"url": "/g/native", "site": "native", "checks": {"country": lambda r: r.get("country") == "India", "notice": lambda r: bool(r.get("notice")), "degree": lambda r: "bachelor" in str(r.get("degree")).lower()}},
        "listbox": {"url": "/g/listbox", "site": "listbox", "checks": {"country": lambda r: r.get("country") == "India", "authorized": lambda r: r.get("authorized") == "Yes", "notice": lambda r: bool(r.get("notice"))}},
        "college_exact": {"url": "/g/college?college=exact", "site": "college", "checks": {"school": school("exact")}},
        "college_alias": {"url": "/g/college?college=alias", "site": "college", "checks": {"school": school("alias")}},
        "college_other": {"url": "/g/college?college=other", "site": "college", "checks": {"school": school("other")}},
        "college_live": {"url": "/g/college_live?college=other", "site": "college_live", "checks": {"school": school("other")}},
        "virtual": {"url": "/g/virtual?college=alias", "site": "virtual", "checks": {"school": school("alias")}},
        "multi": {"url": "/g/multi", "site": "multi", "checks": {"skills": lambda r: "Python" in (r.get("skills") or [])}},
        "wd_skills": {"url": "/g/wd_skills", "site": "wd_skills", "checks": {
            "python row": lambda r: "Python (Programming Language)" in (r.get("skills") or []),
            "no decoys": lambda r: not set(r.get("skills") or []) & {"Certified Python Developer", "Python Django", "SQL Server"},
            "resume": lambda r: str(r.get("resume") or "").lower().endswith(".pdf")}},
        "selfid": {"url": "/g/selfid", "site": "selfid", "checks": {"disability": lambda r: bool(r.get("disability")),
                   "name signature": lambda r: has(r.get("sig_name"), pe["first_name"]), "date": lambda r: bool(r.get("sig_date"))}},
        "visual": {"url": "/g/visual", "site": "visual", "checks": {"full name": lambda r: has(r.get("name"), pe["first_name"]) and has(r.get("name"), pe["last_name"])}},
        "overlay": {"url": "/g/overlay", "site": "overlay", "checks": {"name": lambda r: bool(r.get("name")), "country": lambda r: r.get("country") == "India"}},
        "shadow": {"url": "/g/shadow", "site": "shadow", "checks": {"name": lambda r: bool(r.get("name")), "city": lambda r: bool(r.get("city"))}},
        "iframe": {"url": "/g/iframe", "site": "iframe", "checks": {"name": lambda r: bool(r.get("name")), "country": lambda r: r.get("country") == "India"}},
        "naukri": {"url": "/g/naukri", "site": "naukri", "checks": {"office yes": lambda r: r.get("office") == "Yes", "ctc": lambda r: bool(str(r.get("ctc")).strip()), "expected ctc": lambda r: bool(str(r.get("ectc")).strip()),
                                                                   "notice": lambda r: bool(r.get("notice")), "experience": lambda r: str(r.get("exp")).strip() != "", "project": lambda r: len(str(r.get("project"))) > 20}},
    }
    return out


def repeats(steps: list[str]) -> int:
    """Longest run of the same log message (time prefix stripped): a stubborn agent repeats itself."""
    best = cur = 1
    for a, b in zip(steps, steps[1:]):
        cur = cur + 1 if re.sub(r"^\s*\d+s\s*", "", a) == re.sub(r"^\s*\d+s\s*", "", b) else 1
        best = max(best, cur)
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()
    prof, resume, ud = profile_and_resume()
    from tests.mock_portals.server import start
    srv, base = start(0)
    from scripts.apply_site import local_ai
    from applybot import brain, cloud
    cloud.ai = local_ai
    cloud.alive = lambda job_id: None
    cloud.account = lambda domain, email: None
    brain.MEM_DIR = Path(tempfile.mkdtemp(prefix="mockmem_"))
    from playwright.sync_api import sync_playwright
    from applybot.engine import Run

    os.environ.setdefault("APPLYBOT_CACHE_DIR", tempfile.mkdtemp(prefix="plancache_"))   # one fresh plan cache per test session (a second run of the same portal replays it)
    allsc = scenarios(prof)
    names = a.names or list(allsc)
    summary = []
    with sync_playwright() as p:
        for name in names:
            sc = allsc[name]
            import urllib.request
            urllib.request.urlopen(base + "/__reset").read()
            brain.MEM_DIR = Path(tempfile.mkdtemp(prefix="mockmem_"))
            browser = p.chromium.launch(headless=not a.show)
            ctx = browser.new_context(viewport={"width": 1366, "height": 850}, locale="en-IN")
            ctx.set_default_timeout(15000)
            t0 = time.time()
            print(f"\n=== {name}  {sc['url']}", flush=True)
            run = Run(ctx, {"id": 0, "url": base + sc["url"], "title": "", "company": "MockCo", "uid": "mock-" + name}, json.loads(json.dumps(prof)), [], resume, False)
            status, detail = "failed", ""
            try:
                status, detail = run.run()   # Playwright's sync API is bound to this thread: no worker thread, the run has its own limits
            except Exception as exc:  # noqa: BLE001
                detail = f"runner error: {exc}"
            res = json.loads(urllib.request.urlopen(base + "/__result?site=" + sc["site"]).read())
            fails = []
            for label, fn in sc["checks"].items():
                try:
                    ok = bool(fn(res))
                except Exception:  # noqa: BLE001
                    ok = False
                if not ok:
                    fails.append(label)
            rep = repeats(run.steps)
            verdict = "PASS" if res and not fails else "FAIL"
            n_ai = sum(1 for x in run.steps if " AI plan (" in x or "AI decides" in x)
            n_cached = sum(1 for x in run.steps if "cached plan (" in x)
            print(f"--- {name}: {verdict}  status={status} {time.time() - t0:.0f}s steps={len(run.steps)} ai-pages={n_ai} cached-pages={n_cached} max-repeat={rep}" + (f"  wrong/missing: {fails}" if fails else ""), flush=True)
            if verdict == "FAIL":
                print("    detail:", detail[:200])
                print("    got:", json.dumps(res, ensure_ascii=False)[:600])
            summary.append((name, verdict, fails, rep, int(time.time() - t0)))
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
    print("\n==== SUMMARY")
    for n, v, f, rep, s in summary:
        print(f"{v}  {n:14} {s:4}s  repeat={rep}  {f if f else ''}")
    print(f"{sum(1 for x in summary if x[1] == 'PASS')}/{len(summary)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
