"""Judge failed company-site runs from their flight-recorder traces (applybot/trace.py) - no human description of symptoms needed.

For each run that did not end in "applied", the last steps (screenshot + the browser's accessibility tree + what the runner believed + what it
did) go to a strong vision model on NVIDIA (free). It answers, per run:
  verdict   perception | reasoning | action | blocker | time | ok
  screen    what the screen really showed / asked
  believed  what the runner believed
  mistake   the first wrong step and why
  fix       the GENERAL fix (a rule for all sites, never "on site X click Y")
Results: reports/site_diagnosis_<date>.md (+ .json). Nothing on the pages is touched.

  python -m scripts.diagnose_site_runs                 # every failed trace of the last 3 days
  python -m scripts.diagnose_site_runs --days 1 --uid Careers:123
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# strongest first; all read images. kimi is often "Overloaded" (503) on the free tier (Dec 4): wait and retry, then the next model.
MODELS = ["moonshotai/kimi-k3.1-pro", "mistralai/mistral-large-4-1t-a52b", "nvidia/nemotron-3.5-super-vl-120b-a12b"]
URL = "https://integrate.api.nvidia.com/v1/chat/completions"
LAST_STEPS = 4      # steps described in text
LAST_SHOTS = 2      # of those, how many screenshots are attached

PROMPT = """You audit an automated job-application runner that fills company career-site forms (Workday, Oracle, SuccessFactors, custom sites).
The run did NOT finish. You get its final outcome and its last steps. For every step: the real screenshot (for the last ones), the browser's
ACCESSIBILITY TREE (ground truth of what is on the page), what the RUNNER BELIEVED (its own snapshot: page kind, fields with values,
buttons, errors) and what it DID next (its log lines).

Find the FIRST step where things went wrong and classify the root cause:
- perception: the runner's belief differs from the screen/accessibility tree (missed or mislabelled field, wrong value read back, a button or
  dropdown option it did not see, an error it did not notice, a dialog it did not know was open, wrong page kind)
- reasoning: the belief was right but the decision was wrong (wrong answer, wrong button, gave up or asked the owner although the answer
  was available, repeated an action that had not worked)
- action: the right action was chosen but did not take effect on the page (typed value lost, click had no effect, dropdown not committed)
- blocker: nothing automated may pass it honestly (CAPTCHA, posting closed, document like PAN/Aadhaar required, site down, needs a human sign-in)
- time: everything was right but a time limit killed a run that was progressing
- ok: the run actually succeeded (e.g. a thank-you page is visible) but was reported as a failure

Give the GENERAL fix: a rule that would work on every site (e.g. "re-read a combobox after choosing and retry with the option's exact text"),
never "on site X click Y". Answer ONLY with JSON:
{"verdict": "...", "step": <number>, "screen": "...", "believed": "...", "mistake": "...", "fix": "...", "confidence": "high|medium|low"}"""


def _env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass


def _keys() -> list[str]:
    ks = [os.environ.get("NVIDIA_API_KEY", "")] + [os.environ.get(f"NVIDIA_API_KEY{i}", "") for i in range(1, 10)]
    return [k for k in ks if k]


def _user_dir() -> Path:
    users = ROOT / "users"
    cands = [d for d in users.iterdir() if d.is_dir() and (d / "site_trace").is_dir()] if users.is_dir() else []
    if not cands:
        raise SystemExit("no users/<id>/site_trace yet: run a company-site job first")
    return max(cands, key=lambda d: (d / "site_trace").stat().st_mtime)


def _runs(udir: Path, days: float, uid: str) -> list[Path]:
    cut = time.time() - days * 86400
    out = []
    for d in (udir / "site_trace").iterdir():
        res = d / "result.json"
        if not d.is_dir() or not res.exists() or res.stat().st_mtime < cut:
            continue
        if uid and re.sub(r"[^A-Za-z0-9._-]+", "_", uid) != d.name:
            continue
        r = json.loads(res.read_text(encoding="utf-8"))
        if r.get("status") != "applied" or uid:
            out.append(d)
    return sorted(out, key=lambda d: (d / "result.json").stat().st_mtime)


def _content(d: Path) -> list[dict]:
    job = json.loads((d / "job.json").read_text(encoding="utf-8")) if (d / "job.json").exists() else {}
    res = json.loads((d / "result.json").read_text(encoding="utf-8"))
    steps = sorted(d.glob("[0-9][0-9][0-9].json"))[-LAST_STEPS:]
    parts: list[dict] = [{"type": "text", "text": PROMPT + f"\n\nJOB: {job.get('title', '')} at {job.get('company', '')} ({job.get('url', '')})\n"
                          f"OUTCOME: {res.get('status')}: {res.get('detail') or res.get('error')} after {res.get('seconds')} s, {res.get('steps')} steps\n"}]
    for i, sp in enumerate(steps):
        s = json.loads(sp.read_text(encoding="utf-8"))
        ours = dict(s.get("ours") or {})
        text = ours.pop("text", "")
        parts.append({"type": "text", "text": f"\n===== STEP {s['n']} at {s['t']} s  url: {s.get('url', '')}\n"
                      f"RUNNER BELIEVED: {json.dumps(ours, ensure_ascii=False)[:5000]}\nPAGE TEXT (start): {text[:800]}\n"
                      f"ACCESSIBILITY TREE:\n{(s.get('aria') or '')[:6000]}\n"
                      f"RUNNER DID NEXT:\n" + "\n".join(s.get("did") or ["(nothing logged)"])[:3000]})
        shot = sp.with_suffix(".jpg")
        if i >= len(steps) - LAST_SHOTS and shot.exists():
            parts.append({"type": "text", "text": f"Screenshot of step {s['n']}:"})
            parts.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(shot.read_bytes()).decode()}})
    return parts


def _ask(parts: list[dict], keys: list[str]) -> dict:
    last = ""
    for model in MODELS:
        for k in keys:
            try:
                r = requests.post(URL, headers={"Authorization": "Bearer " + k}, timeout=240,
                                  json={"model": model, "messages": [{"role": "user", "content": parts}], "max_tokens": 8000, "temperature": 0.2})
                if r.status_code in (429, 503):   # rate limit / free-tier queue full: wait, try the next key
                    last = f"{r.status_code} {r.text[:80]}"
                    time.sleep(10)
                    continue
                if not r.ok:
                    last = f"{r.status_code} {r.text[:120]}"
                    break    # this model refuses (too large / no images): next model
                txt = (r.json()["choices"][0]["message"].get("content") or "")
                m = re.search(r"\{.*\}", txt, re.S)
                if m:
                    out = json.loads(m.group(0))
                    out["model"] = model
                    return out
                last = "no JSON: " + txt[:120]
            except (requests.RequestException, ValueError, KeyError) as e:
                last = str(e)[:120]
    return {"verdict": "unjudged", "mistake": last}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=3)
    ap.add_argument("--uid", default="")
    a = ap.parse_args()
    _env()
    keys = _keys()
    if not keys:
        raise SystemExit("no NVIDIA_API_KEY in .env")
    udir = _user_dir()
    runs = _runs(udir, a.days, a.uid)
    print(f"{len(runs)} run(s) to judge")
    rows = []
    for d in runs:
        t = time.time()
        v = _ask(_content(d), keys)
        v["run"] = d.name
        v["outcome"] = json.loads((d / "result.json").read_text(encoding="utf-8")).get("detail", "")[:200]
        rows.append(v)
        print(f"  {d.name[:40]:40} {v.get('verdict', '?'):11} {round(time.time() - t)} s  {str(v.get('fix', v.get('mistake', '')))[:110]}")
    day = time.strftime("%Y-%m-%d")
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / f"site_diagnosis_{day}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    cnt = Counter(r.get("verdict") for r in rows)
    md = [f"# Company-site failures judged from traces ({day})", "", "Verdicts: " + ", ".join(f"{k} {n}" for k, n in cnt.most_common()), ""]
    for r in rows:
        md += [f"## {r['run']}: {r.get('verdict')} ({r.get('confidence', '')})", f"- Outcome: {r.get('outcome')}", f"- Screen: {r.get('screen', '')}",
               f"- Runner believed: {r.get('believed', '')}", f"- First mistake (step {r.get('step', '?')}): {r.get('mistake', '')}", f"- General fix: {r.get('fix', '')}", ""]
    out = ROOT / "reports" / f"site_diagnosis_{day}.md"
    out.write_text("\n".join(md), encoding="utf-8")
    print("verdicts:", dict(cnt), "->", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
