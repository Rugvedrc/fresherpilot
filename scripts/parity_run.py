"""Benchmark the company-site runner on REAL jobs in DRY mode (fills everything, never presses the final Submit) and score each run.

    python -m scripts.parity_run --from-logs 2026-12-04            # the jobs the runner tried on that day (logs/site_runs headers)
    python -m scripts.parity_run --from-logs 2026-12-04 --old      # the same jobs with the OLD layered runner (APPLYBOT_LOOP=0)
    python -m scripts.parity_run --url <link> --title T --company C [--url ...]
    python -m scripts.parity_run --report                          # table of every scored run so far

Per run: reached the final page (dry run stopped at Submit) / applied-earlier / needs_you reason, wall time, agent turns, model calls per tier,
and FIELD CHECK: the review page text (saved by apply_site on a dry run) is searched for the candidate's own name, e-mail and phone.
Results append to reports/parity_runs.jsonl; --report prints the comparison (old vs new loop) per ATS family.
Nothing is ever submitted: apply_site runs without --live. Portal sign-ins / account creation still happen (that is part of applying)."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "reports" / "parity_runs.jsonl"


def jobs_from_logs(day: str) -> list[dict]:
    jobs, seen = [], set()
    for f in sorted(glob.glob(str(ROOT / "logs" / "site_runs" / "*.log"))):
        uid = Path(f).stem
        for line in Path(f).read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^===== (\S+) (.*?) \| (.*?) \| (\S+)\s*$", line)
            if m and m.group(1).startswith(day) and m.group(4) not in seen:
                seen.add(m.group(4))
                jobs.append({"uid": uid, "company": m.group(2), "title": m.group(3), "url": m.group(4)})
    return jobs


def family(url: str) -> str:
    try:
        from applybot import plancache
        from urllib.parse import urlparse
        return plancache.family(urlparse(url).hostname or "") or (urlparse(url).hostname or "")
    except Exception:  # noqa: BLE001
        return ""


def facts() -> dict:
    ud = Path(next(iter(glob.glob(str(ROOT / "users" / "*" / "applicant_profile.json"))))).parent
    p = json.loads((ud / "applicant_profile.json").read_text(encoding="utf-8"))
    pe = p.get("personal") or {}
    return {"ud": ud, "first": str(pe.get("first_name") or ""), "email": str(pe.get("email") or ""), "phone": re.sub(r"\D", "", str(pe.get("phone") or ""))[-10:]}


def app_uid(job: dict) -> str:
    """The job's id in the app (source:id) from the jobs file, by link, else by title + company. '' = not in the app."""
    try:
        f = next(iter(glob.glob(str(ROOT / "users" / "*" / "jobs_cache.json"))))
        jobs = json.loads(Path(f).read_text(encoding="utf-8")).get("jobs") or []
    except (StopIteration, OSError, ValueError):
        return ""
    hit = [x for x in jobs if x.get("url") == job["url"]] or [x for x in jobs if x.get("title") == job.get("title") and x.get("company") == job.get("company")]
    return f"{hit[0]['source']}:{hit[0]['id']}" if len(hit) == 1 else ""


def run_one(job: dict, old: bool, minutes: float, live: bool = False) -> dict:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "APPLYBOT_LOOP": "0" if old else "1"}
    real = app_uid(job) if live else ""
    uid = real or ("parity_" + re.sub(r"[^A-Za-z0-9_-]+", "_", job.get("uid") or job["url"])[:60])
    cmd = [sys.executable, "-u", "-m", "scripts.apply_site", "--url", job["url"], "--title", job.get("title", ""), "--company", job.get("company", ""),
           "--uid", uid, "--keep", "0"]
    if live:   # REAL application: press the final Submit, and write the result into the app (applied mark, log, Telegram) under the job's own id
        cmd += ["--live"] + (["--record"] if real else [])
    t0 = time.time()
    lines: list[str] = []
    try:
        proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env)
        deadline = t0 + minutes * 60
        for line in proc.stdout or []:
            lines.append(line.rstrip())
            print("   " + line.rstrip()[:200], flush=True)
            if time.time() > deadline:
                proc.kill()
                lines.append("KILLED (time limit)")
                break
        proc.wait(timeout=30)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"runner error {exc}")
    secs = time.time() - t0
    res = {}
    for ln in reversed(lines):
        if ln.startswith("RESULT "):
            try:
                res = json.loads(ln[7:])
            except ValueError:
                pass
            break
    f = facts()
    review = f["ud"] / "site_shots" / (re.sub(r"[^A-Za-z0-9_-]+", "_", uid) + "_review.txt")
    field_check = None
    if review.exists() and review.stat().st_mtime > t0:
        txt = review.read_text(encoding="utf-8", errors="replace")
        digits = re.sub(r"\D", "", txt)
        hits = [bool(f["first"]) and f["first"].lower() in txt.lower(), bool(f["email"]) and f["email"].lower() in txt.lower(), bool(f["phone"]) and f["phone"] in digits]
        field_check = f"{sum(hits)}/3"
    out = {"at": datetime.now().isoformat(timespec="seconds"), "runner": "old" if old else "loop", "live": live, "uid": uid, "company": job.get("company"), "title": job.get("title"),
           "url": job["url"], "family": family(job["url"]), "status": res.get("status", "no result"), "detail": str(res.get("detail", ""))[:300],
           "secs": round(secs), "final_page": str(res.get("detail", "")).startswith("DRY RUN"), "field_check": field_check,
           "turns": sum(1 for x in lines if " agent t" in x), "tier2plus": sum(1 for x in lines if re.search(r" agent t[23] ", x)),
           "ai_plans": sum(1 for x in lines if " AI plan (" in x or "AI decides" in x)}
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(out, ensure_ascii=False) + "\n")
    return out


def report() -> None:
    rows = [json.loads(x) for x in OUT.read_text(encoding="utf-8").splitlines() if x.strip()] if OUT.exists() else []
    if not rows:
        print("no runs yet")
        return
    for r in rows:
        good = r["final_page"] or r["status"] in ("applied", "already_applied")
        print(f"{r['at'][:16]} {r['runner']:4}{'*' if r.get('live') else ' '} {'OK ' if good else '-- '} {r['secs']:4}s turns={r['turns']:<3} {r['family'][:18]:18} {str(r['company'])[:22]:22} "
              f"{r['status']:10} {r['field_check'] or '':4} {r['detail'][:90]}")
    for runner in ("old", "loop"):
        rr = [r for r in rows if r["runner"] == runner]
        if rr:
            ok = sum(1 for r in rr if r["final_page"] or r["status"] in ("applied", "already_applied"))
            print(f"{runner}: {ok}/{len(rr)} reached the final page, median {sorted(r['secs'] for r in rr)[len(rr) // 2]} s")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-logs", default="")
    ap.add_argument("--url", action="append", default=[])
    ap.add_argument("--title", action="append", default=[])
    ap.add_argument("--company", action="append", default=[])
    ap.add_argument("--old", action="store_true")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--start", type=int, default=0, help="skip the first N jobs of the list")
    ap.add_argument("--skip", default="", help="regex of companies to skip")
    ap.add_argument("--minutes", type=float, default=12)
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--live", action="store_true", help="REAL applications: press the final Submit and record the result in the app")
    a = ap.parse_args()
    if a.report:
        report()
        return 0
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    jobs = jobs_from_logs(a.from_logs) if a.from_logs else []
    for i, u in enumerate(a.url):
        jobs.append({"url": u, "title": (a.title[i] if i < len(a.title) else ""), "company": (a.company[i] if i < len(a.company) else ""), "uid": f"url{i}"})
    if a.skip:
        jobs = [j for j in jobs if not re.search(a.skip, j.get("company", ""), re.I)]
    for j in jobs[a.start: a.start + a.limit]:
        print(f"\n##### {j.get('company')} | {j.get('title')} | {j['url'][:100]}", flush=True)
        r = run_one(j, a.old, a.minutes, a.live)
        print(f"##### -> {r['status']} {r['secs']} s turns={r['turns']} final_page={r['final_page']} fields={r['field_check']} | {r['detail'][:160]}", flush=True)
    if not a.start:
        report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
