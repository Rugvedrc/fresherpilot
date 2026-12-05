"""FORM LAB: run the company-site runner on every lab page (tests/mock_portals/lab_spec.py) and score EVERY field.

    python -m scripts.form_lab                  # all pages, report -> reports/form_lab_<date>.md
    python -m scripts.form_lab dates typeahead  # chosen pages
    python -m scripts.form_lab --render         # only check the lab pages themselves (load, no JS error, every field drawn)
    python -m scripts.form_lab --show           # visible browser

Per field: what it had to hold (from the candidate profile) vs what the page received. The report groups failures by widget kind and by
label style, so a weakness shows as a pattern ("every 'above' label fails", "calendar never works"), not as one anecdote."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def tokens(p: dict) -> dict:
    pe, edu = p["personal"], (p.get("education") or [{}])[0]
    dob = str(pe.get("date_of_birth") or "")
    y, m, d = (dob.split("-") + ["", "", ""])[:3]
    return {"$first_name": pe.get("first_name", ""), "$last_name": pe.get("last_name", ""), "$email": pe.get("email", ""), "$phone": pe.get("phone", ""),
            "$city": pe.get("city", ""), "$state": pe.get("state", ""), "$pincode": pe.get("pincode", ""), "$cgpa": str(edu.get("cgpa", "")),
            "$field": edu.get("field", ""), "$dob": dob, "$dob_dmy": f"{d}/{m}/{y}",
            "$address": str(pe.get("address", "")).split(",")[0]}


def norm(x) -> str:
    return re.sub(r"\s+", " ", str(x if x is not None else "")).strip().lower()


def check(cond, got, T: dict) -> bool:
    kind = cond[0]
    arg = [T.get(a, a) if isinstance(a, str) else a for a in cond[1:]]
    if kind == "any":
        return True
    if kind == "absent":
        return got in (None, "", 0)
    if kind == "eq":
        return norm(got) == norm(arg[0])
    if kind == "in":
        return norm(got) in {norm(a) for a in arg[0]}
    if kind == "has":
        return norm(arg[0]) in norm(got)
    if kind == "digits":
        want = re.sub(r"\D", "", str(arg[0]))[-10:]
        return bool(want) and re.sub(r"\D", "", str(got)).endswith(want)
    if kind == "true":
        return got is True
    if kind == "false":
        return got in (False, None, "")
    if kind == "empty":
        return got in (None, "", [], False)
    if kind == "nonempty":
        return got not in (None, "", [], False)
    if kind == "len":
        return len(str(got or "").strip()) >= int(arg[0])
    if kind == "list_has":
        return isinstance(got, list) and any(norm(x) == norm(arg[0]) or norm(x).startswith(norm(arg[0]) + " (") for x in got)
    if kind == "list_not":
        return not (isinstance(got, list) and any(norm(x) in {norm(a) for a in arg[0]} for x in got))
    if kind == "date_future":
        try:
            return date.fromisoformat(str(got)[:10]) >= date.today()
        except ValueError:
            return False
    if kind == "year":
        return str(got).startswith(str(arg[0]))
    if kind == "range":
        try:
            return float(arg[0]) <= float(got) <= float(arg[1])
        except (TypeError, ValueError):
            return False
    if kind == "count":
        return str(got) == str(arg[0])
    return False


def field_rows(P: dict) -> list[tuple]:
    """(key, kind, style, required, [conditions]) for every scored value of a page."""
    out = []
    for f in P["fields"]:
        if f.get("expect") is None:
            continue
        conds = f["expect"] if isinstance(f["expect"], list) else [f["expect"]]
        out.append((f["key"], f["kind"] + (f"/{f.get('mode') or f.get('variant') or f.get('type') or ''}".rstrip("/")), f.get("style", "-"), bool(f.get("req")), conds))
    for k, c in (P.get("extra_expect") or {}).items():
        out.append((k, "extra", "-", True, [c]))
    return out


def render_check(base: str, names: list[str], pages: dict) -> int:
    from playwright.sync_api import sync_playwright
    bad = 0
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        for n in names:
            pg = b.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(f"{base}/lab/{n}")
            pg.wait_for_timeout(2200)
            text = pg.inner_text("body")
            drawn = pg.evaluate("() => Object.keys(LAB.values).length")
            flds = pages[n]["steps"][0]["fields"] if pages[n].get("steps") else pages[n]["fields"]
            want = len([f for f in flds if f["kind"] not in ("html", "repeat", "stickyfooter")])
            ok = not errs and "JS error" not in text and drawn >= want
            bad += not ok
            print(f"{'OK ' if ok else 'BAD'} {n:15} values={drawn} fields={want} {errs[:2] if errs else ''}")
            pg.close()
        b.close()
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--render", action="store_true")
    a = ap.parse_args()
    from scripts.test_portals import profile_and_resume
    from tests.mock_portals import lab_spec
    from tests.mock_portals.server import colleges, start

    prof, resume, _ud = profile_and_resume()
    T = tokens(prof)
    pages = lab_spec.pages(colleges("alias"))
    names = a.names or list(pages)
    srv, base = start(0)
    if a.render:
        return render_check(base, names, pages)

    from scripts.apply_site import local_ai
    from applybot import brain, cloud
    cloud.ai = local_ai
    cloud.alive = lambda job_id: None
    cloud.account = lambda domain, email: None
    os.environ.setdefault("APPLYBOT_CACHE_DIR", tempfile.mkdtemp(prefix="labcache_"))
    from playwright.sync_api import sync_playwright
    from applybot.engine import Run

    rows: list[dict] = []
    page_res: list[dict] = []
    with sync_playwright() as p:
        for n in names:
            P = pages[n]
            urllib.request.urlopen(base + "/__reset").read()
            brain.MEM_DIR = Path(tempfile.mkdtemp(prefix="labmem_"))
            browser = p.chromium.launch(headless=not a.show)
            ctx = browser.new_context(viewport={"width": 1366, "height": 850}, locale="en-IN")
            ctx.set_default_timeout(15000)
            t0 = time.time()
            print(f"\n=== {n}", flush=True)
            run = Run(ctx, {"id": 0, "url": f"{base}/lab/{n}", "title": "", "company": "LabCo", "uid": "lab-" + n}, json.loads(json.dumps(prof)), [], resume, False)
            status, detail = "failed", ""
            try:
                status, detail = run.run()
            except Exception as exc:  # noqa: BLE001
                detail = f"runner error: {exc}"
            secs = int(time.time() - t0)
            res = json.loads(urllib.request.urlopen(base + "/__result?site=" + P["site"]).read() or b"{}")
            submitted = bool(res)
            if not submitted:   # nothing was submitted: score what the page HOLDS now (so a stuck page still shows which fields were right)
                try:
                    res = run.page.evaluate("() => JSON.parse(JSON.stringify(LAB.values))") or {}
                except Exception:  # noqa: BLE001
                    res = {}
            want_status = P.get("expect_status")
            status_ok = (status in want_status if isinstance(want_status, list) else status == want_status) if want_status else submitted
            fails = 0
            for key, kind, style, req, conds in field_rows(P):
                got = res.get(key)
                ok = all(check(c, got, T) for c in conds)
                fails += not ok
                rows.append({"page": n, "key": key, "kind": kind, "style": style, "req": req, "ok": ok, "got": got, "want": conds})
            page_res.append({"page": n, "status": status, "detail": detail[:160], "submitted": submitted, "status_ok": status_ok, "secs": secs, "fails": fails,
                             "turns": sum(1 for x in run.steps if " agent t" in x)})
            print(f"--- {n}: {'PASS' if status_ok and not fails else 'FAIL'} status={status} submitted={submitted} {secs}s field-fails={fails}"
                  + (f" | {detail[:120]}" if not status_ok else ""), flush=True)
            for r in rows:
                if r["page"] == n and not r["ok"]:
                    print(f"     x {r['key']:14} {r['kind']:16} {r['style']:11} got={json.dumps(r['got'], ensure_ascii=False)[:70]} want={r['want']}", flush=True)
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
    srv.shutdown()
    report(rows, page_res)
    return 0


def report(rows: list[dict], page_res: list[dict]) -> None:
    ok_n = sum(r["ok"] for r in rows)
    lines = [f"# Form lab {datetime.now():%Y-%m-%d %H:%M}", "",
             f"**Fields right: {ok_n}/{len(rows)}** · pages ending as expected: {sum(p['status_ok'] for p in page_res)}/{len(page_res)}", "",
             "## Pages", "", "| page | ends as expected | submitted | time | wrong fields | status / detail |", "|---|---|---|---|---|---|"]
    for p in page_res:
        lines.append(f"| {p['page']} | {'yes' if p['status_ok'] else 'NO'} | {p['submitted']} | {p['secs']} s | {p['fails']} | {p['status']}: {p['detail'][:80]} |")
    for title, key in (("By widget kind", "kind"), ("By label style", "style")):
        agg: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for r in rows:
            agg[r[key]][0] += r["ok"]
            agg[r[key]][1] += 1
        lines += ["", f"## {title}", "", "| " + key + " | right | of |", "|---|---|---|"]
        for k, (g, t) in sorted(agg.items(), key=lambda kv: kv[1][0] / max(kv[1][1], 1)):
            lines.append(f"| {k} | {g} | {t} |")
    lines += ["", "## Wrong fields", "", "| page | field | kind | label style | required | got | wanted |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        if not r["ok"]:
            lines.append(f"| {r['page']} | {r['key']} | {r['kind']} | {r['style']} | {r['req']} | `{json.dumps(r['got'], ensure_ascii=False)[:60]}` | {r['want']} |")
    out = ROOT / "reports" / f"form_lab_{datetime.now():%Y-%m-%d_%H%M}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nFIELDS RIGHT {ok_n}/{len(rows)}; report: {out}")


if __name__ == "__main__":
    sys.exit(main())
